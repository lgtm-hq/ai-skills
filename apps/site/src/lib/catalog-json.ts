import { z } from "astro/zod";
import { CHANNELS, SCHEMA_VERSION } from "./provenance";
import { githubUrl, markdownRoute, REPO_URL, siteUrl, skillRoute } from "./routes";
import { namedPackages, skillTriggers, ungroupedSkills, type SiteData } from "./site-data";

const id = z.string().regex(/^[a-z0-9][a-z0-9-]*$/);
const url = z.url();

/** JSON Schema source for /catalog.json, also published as /catalog.schema.json. */
export const catalogSchema = z
  .object({
    schema_version: z.literal(SCHEMA_VERSION),
    version: z.string().min(1),
    commit_sha: z.string().regex(/^([0-9a-f]{40}|unknown)$/),
    channel: z.enum(CHANNELS),
    source: z.object({ repository: url, files: z.array(z.string()) }).strict(),
    counts: z
      .object({
        bundles: z.number().int().nonnegative(),
        skills: z.number().int().nonnegative(),
        ungrouped_skills: z.number().int().nonnegative(),
        vendors: z.number().int().nonnegative(),
      })
      .strict(),
    bundles: z.array(
      z
        .object({ id, name: z.string(), description: z.string(), skills: z.array(id), url })
        .strict(),
    ),
    ungrouped: z.array(id),
    skills: z.array(
      z
        .object({
          id,
          name: z.string(),
          description: z.string(),
          triggers: z.array(z.string()),
          bundle: id.nullable(),
          url,
          markdown_url: url,
          source_url: url,
        })
        .strict(),
    ),
    vendors: z.array(
      z
        .object({
          id,
          repo: z.string(),
          sha: z.string().regex(/^[0-9a-f]{40}$/),
          license: z.string(),
          homepage: url,
          pinned_url: url,
          plugins: z.array(
            z
              .object({
                id,
                description: z.string(),
                skills: z.union([z.literal("*"), z.array(z.string())]),
              })
              .strict(),
          ),
        })
        .strict(),
    ),
  })
  .strict();

export type Catalog = z.infer<typeof catalogSchema>;

/** Source files the catalog is generated from, relative to the repository root. */
export const CATALOG_SOURCES = [
  "bundles.yaml",
  "vendors.yaml",
  "skills/*/SKILL.md",
  "pyproject.toml",
];

/** Build and validate the machine-readable catalog. */
export function buildCatalog(data: SiteData): Catalog {
  const bundles = namedPackages(data);
  const ungrouped = ungroupedSkills(data);
  return catalogSchema.parse({
    ...data.provenance,
    source: { repository: REPO_URL, files: CATALOG_SOURCES },
    counts: {
      bundles: bundles.length,
      skills: data.skills.length,
      ungrouped_skills: ungrouped.length,
      vendors: data.vendors.length,
    },
    bundles: bundles.map((entry) => ({
      id: entry.id,
      name: entry.data.name,
      description: entry.data.description,
      skills: entry.data.skills,
      url: siteUrl(`skills/#package-${entry.id}`),
    })),
    ungrouped: ungrouped.map((skill) => skill.id),
    skills: data.skills.map((skill) => ({
      id: skill.id,
      name: skill.name,
      description: skill.description,
      triggers: skillTriggers(skill.description),
      bundle: skill.grouped ? skill.packageId : null,
      url: siteUrl(skillRoute(skill.id)),
      markdown_url: siteUrl(markdownRoute(skillRoute(skill.id))),
      source_url: githubUrl(`skills/${skill.id}/SKILL.md`),
    })),
    vendors: data.vendors.map(({ id: vendorId, data: vendor }) => ({
      id: vendorId,
      repo: vendor.repo,
      sha: vendor.sha,
      license: vendor.license,
      homepage: vendor.homepage,
      pinned_url: `https://github.com/${vendor.repo}/tree/${vendor.sha}`,
      plugins: vendor.plugins,
    })),
  });
}

/** JSON Schema (draft 2020-12) for /catalog.json. */
export function catalogJsonSchema(): Record<string, unknown> {
  return {
    $id: siteUrl("catalog.schema.json"),
    title: "ai-skills catalog",
    ...z.toJSONSchema(catalogSchema),
  };
}
