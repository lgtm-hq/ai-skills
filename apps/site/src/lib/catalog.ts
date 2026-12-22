import { z } from "astro/zod";

/** Id of the synthetic package that holds skills outside every named group. */
export const UNGROUPED_ID = "other";

const bundlesFileSchema = z.object({
  packages: z.array(
    z.object({
      id: z.string().min(1),
      name: z.string().min(1).optional(),
      description: z.string().min(1).optional(),
      "x-legacy-ungrouped": z.boolean().optional(),
      capabilities: z.array(z.object({ path: z.string().regex(/^skills\/[^/]+$/) })),
    }),
  ),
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
 * Turn ai-skills.yaml into ordered package entries. Ungrouped skills become one
 * trailing `other` entry, matching the installer's "Other" bucket.
 */
export function parseBundles(raw: unknown): PackageEntry[] {
  const file = bundlesFileSchema.parse(raw);
  return file.packages.map((group, order) => {
    const grouped = !group["x-legacy-ungrouped"];
    if (!grouped && group.id !== UNGROUPED_ID) {
      throw new Error(`Ungrouped skills must use the id "${UNGROUPED_ID}"`);
    }
    if (grouped && group.id === UNGROUPED_ID) {
      throw new Error(`ai-skills.yaml group id "${UNGROUPED_ID}" is reserved by the site`);
    }
    if (grouped && (!group.name || !group.description)) {
      throw new Error(`Missing metadata for ${group.id}`);
    }
    return {
      id: group.id,
      data: {
        name: group.name ?? "Other",
        description: group.description ?? "Skills that ship outside the named packages.",
        skills: group.capabilities.map(({ path }) => path.slice("skills/".length)),
        order,
        grouped,
      },
    };
  });
}

const vendorsFileSchema = z.object({
  vendors: z.array(
    z.object({
      id: z.string().min(1),
      repo: z.string().min(1),
      sha: z.string().regex(/^[0-9a-f]{40}$/),
      license: z.string().min(1),
      homepage: z.url(),
      mapping: z.object({
        packages: z
          .array(
            z.object({
              id: z.string().min(1),
              description: z.string().min(1),
              skills: z.union([z.literal("*"), z.array(z.string())]).optional(),
            }),
          )
          .default([]),
      }),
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

/** Turn ai-skills.yaml into ordered vendor entries with their pinned commits. */
export function parseVendors(raw: unknown): { id: string; data: VendorData }[] {
  return vendorsFileSchema.parse(raw).vendors.map((vendor, order) => ({
    id: vendor.id,
    data: {
      repo: vendor.repo,
      sha: vendor.sha,
      license: vendor.license,
      homepage: vendor.homepage,
      order,
      plugins: vendor.mapping.packages.map((plugin) => ({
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
