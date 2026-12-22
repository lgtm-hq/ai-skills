import { readFile } from "node:fs/promises";
import { defineCollection } from "astro:content";
import { glob, type Loader } from "astro/loaders";
import { z } from "astro/zod";
import { parse } from "yaml";
import {
  packageSchema,
  parseBundles,
  parseVendors,
  projectVersion,
  vendorSchema,
} from "./lib/catalog";
import { evidenceSchema } from "./lib/parity";
import { DOCS_PATTERN, docIdFromPath } from "./lib/routes";

/**
 * Every collection reads the repository in place; nothing is copied into the
 * site. Paths are relative to apps/site, the Astro project root.
 */
const REPO = "../../";

function repoFileLoader(
  name: string,
  file: string,
  toEntries: (text: string) => { id: string; data: Record<string, unknown> }[],
): Loader {
  return {
    name,
    load: async ({ config, store, parseData, watcher, logger }) => {
      const url = new URL(`${REPO}${file}`, config.root);
      const sync = async (): Promise<void> => {
        const entries = toEntries(await readFile(url, "utf8"));
        store.clear();
        for (const entry of entries) {
          store.set({ id: entry.id, data: await parseData(entry) });
        }
        logger.info(`Loaded ${entries.length} entries from ${file}`);
      };
      await sync();
      watcher?.add(url.pathname);
      watcher?.on("change", (changed) => {
        if (changed === url.pathname) void sync();
      });
    },
  };
}

const docs = defineCollection({
  loader: glob({
    pattern: DOCS_PATTERN,
    base: `${REPO}docs`,
    generateId: ({ entry }) => docIdFromPath(entry),
  }),
});

const skills = defineCollection({
  loader: glob({
    pattern: "*/SKILL.md",
    base: `${REPO}skills`,
    generateId: ({ entry }) => entry.split("/")[0] ?? entry,
  }),
  schema: z.object({
    name: z.string(),
    description: z.string(),
  }),
});

const packages = defineCollection({
  loader: repoFileLoader("bundles-yaml", "ai-skills.yaml", (text) => parseBundles(parse(text))),
  schema: packageSchema,
});

const vendors = defineCollection({
  loader: repoFileLoader("vendors-yaml", "ai-skills.yaml", (text) => parseVendors(parse(text))),
  schema: vendorSchema,
});

const release = defineCollection({
  loader: repoFileLoader("pyproject-version", "pyproject.toml", (text) => [
    { id: "current", data: { version: projectVersion(text) } },
  ]),
  schema: z.object({ version: z.string() }),
});

const parity = defineCollection({
  loader: glob({
    pattern: "**/*.yaml",
    base: `${REPO}docs/parity/evidence`,
    generateId: ({ entry }) => entry.replace(/\.yaml$/, ""),
  }),
  schema: evidenceSchema,
});

export const collections = { docs, skills, packages, vendors, release, parity };
