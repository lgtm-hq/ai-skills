import { z } from "astro/zod";

/** Id of the synthetic package that holds skills outside every named group. */
export const UNGROUPED_ID = "other";

const bundlesFileSchema = z.object({
  groups: z.record(
    z.string(),
    z.object({
      id: z.string().min(1),
      name: z.string().min(1),
      description: z.string().min(1),
      skills: z.array(z.string().min(1)),
    }),
  ),
  ungrouped: z.array(z.string().min(1)).default([]),
});

export const packageSchema = z.object({
  name: z.string(),
  description: z.string(),
  skills: z.array(z.string()),
  order: z.number().int(),
  grouped: z.boolean(),
});

export type PackageData = z.infer<typeof packageSchema>;
export interface PackageEntry {
  id: string;
  data: PackageData;
}

/**
 * Turn bundles.yaml into ordered package entries. Ungrouped skills become one
 * trailing `other` entry, matching the installer's "Other" bucket.
 */
export function parseBundles(raw: unknown): PackageEntry[] {
  const file = bundlesFileSchema.parse(raw);
  const entries: PackageEntry[] = Object.values(file.groups).map((group, order) => ({
    id: group.id,
    data: {
      name: group.name,
      description: group.description,
      skills: group.skills,
      order,
      grouped: true,
    },
  }));
  if (entries.some((entry) => entry.id === UNGROUPED_ID)) {
    throw new Error(`bundles.yaml group id "${UNGROUPED_ID}" is reserved by the site`);
  }
  if (file.ungrouped.length > 0) {
    entries.push({
      id: UNGROUPED_ID,
      data: {
        name: "Other",
        description: "Skills that ship outside the named packages.",
        skills: file.ungrouped,
        order: entries.length,
        grouped: false,
      },
    });
  }
  return entries;
}

const vendorsFileSchema = z.object({
  vendors: z.array(
    z.object({
      id: z.string().min(1),
      repo: z.string().min(1),
      sha: z.string().regex(/^[0-9a-f]{40}$/),
      license: z.string().min(1),
      homepage: z.url(),
      plugins: z
        .array(
          z.object({
            id: z.string().min(1),
            description: z.string().min(1),
            skills: z.union([z.literal("*"), z.array(z.string())]).optional(),
          }),
        )
        .default([]),
    }),
  ),
});

export const vendorSchema = z.object({
  repo: z.string(),
  sha: z.string(),
  license: z.string(),
  homepage: z.string(),
  order: z.number().int(),
  plugins: z.array(
    z.object({
      id: z.string(),
      description: z.string(),
      skills: z.union([z.literal("*"), z.array(z.string())]),
    }),
  ),
});

export type VendorData = z.infer<typeof vendorSchema>;

/** Turn vendors.yaml into ordered vendor entries with their pinned commits. */
export function parseVendors(raw: unknown): { id: string; data: VendorData }[] {
  return vendorsFileSchema.parse(raw).vendors.map((vendor, order) => ({
    id: vendor.id,
    data: {
      repo: vendor.repo,
      sha: vendor.sha,
      license: vendor.license,
      homepage: vendor.homepage,
      order,
      plugins: vendor.plugins.map((plugin) => ({
        id: plugin.id,
        description: plugin.description.trim(),
        skills: plugin.skills ?? "*",
      })),
    },
  }));
}

/** Map each skill id to the package that ships it. */
export function packageBySkill(packages: PackageEntry[]): Map<string, PackageEntry> {
  const owners = new Map<string, PackageEntry>();
  for (const entry of packages) {
    for (const skill of entry.data.skills) {
      const existing = owners.get(skill);
      if (existing) {
        throw new Error(`skill "${skill}" is listed in "${existing.id}" and "${entry.id}"`);
      }
      owners.set(skill, entry);
    }
  }
  return owners;
}

/** Read the release version from the `[project]` table of pyproject.toml. */
export function projectVersion(pyproject: string): string {
  const table = /^\[project\]\s*$([\s\S]*?)(?=^\[|(?![\s\S]))/m.exec(pyproject)?.[1] ?? "";
  const version = /^version\s*=\s*"([^"]+)"/m.exec(table)?.[1];
  if (!version) throw new Error("pyproject.toml has no [project] version");
  return version;
}
