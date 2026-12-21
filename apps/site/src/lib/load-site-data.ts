import { getCollection, getEntry } from "astro:content";
import { packageBySkill } from "./catalog";
import { resolveProvenance } from "./provenance";
import type { SiteData } from "./site-data";

let cached: Promise<SiteData> | undefined;

async function load(): Promise<SiteData> {
  const [release, packageEntries, skillEntries, vendorEntries] = await Promise.all([
    getEntry("release", "current"),
    getCollection("packages"),
    getCollection("skills"),
    getCollection("vendors"),
  ]);
  if (!release) throw new Error("pyproject.toml version was not loaded");
  const packages = packageEntries
    .map(({ id, data }) => ({ id, data }))
    .sort((a, b) => a.data.order - b.data.order);
  const owners = packageBySkill(packages);
  const skillIds = new Set(skillEntries.map((entry) => entry.id));
  for (const id of owners.keys()) {
    if (!skillIds.has(id))
      throw new Error(`ai-skills.yaml lists "${id}" but skills/${id}/ is missing`);
  }
  const skills = skillEntries
    .map((entry) => {
      const owner = owners.get(entry.id);
      if (!owner) throw new Error(`skills/${entry.id}/ is not listed in ai-skills.yaml`);
      return {
        id: entry.id,
        name: entry.data.name,
        description: entry.data.description.replace(/\s+/g, " ").trim(),
        packageId: owner.id,
        packageName: owner.data.name,
        grouped: owner.data.grouped,
      };
    })
    .sort((a, b) => a.id.localeCompare(b.id));
  const vendors = vendorEntries
    .map(({ id, data }) => ({ id, data }))
    .sort((a, b) => a.data.order - b.data.order);
  return { provenance: resolveProvenance(release.data.version), packages, skills, vendors };
}

/** Load and join the repository catalogs once per build. */
export function loadSiteData(): Promise<SiteData> {
  cached ??= load();
  return cached;
}
