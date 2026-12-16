import type { PackageEntry, VendorData } from "./catalog";
import type { Provenance } from "./provenance";

/** A skill joined with the package that ships it. */
export interface SkillInfo {
  id: string;
  name: string;
  description: string;
  packageId: string;
  packageName: string;
  grouped: boolean;
}

export interface VendorEntry {
  id: string;
  data: VendorData;
}

/** Everything the generated pages and agent artifacts read from the repo. */
export interface SiteData {
  provenance: Provenance;
  packages: PackageEntry[];
  skills: SkillInfo[];
  vendors: VendorEntry[];
}

/** Named packages only: the synthetic `other` bucket is not a package. */
export function namedPackages(data: Pick<SiteData, "packages">): PackageEntry[] {
  return data.packages.filter((entry) => entry.data.grouped);
}

/** Skills outside every named package. */
export function ungroupedSkills(data: Pick<SiteData, "skills">): SkillInfo[] {
  return data.skills.filter((skill) => !skill.grouped);
}

/**
 * Sentences of a skill description that say when to use it. Descriptions put
 * their trigger in sentences that start with "Use".
 */
export function skillTriggers(description: string): string[] {
  return description
    .replace(/\s+/g, " ")
    .split(/(?<=[.!?])\s+(?=[A-Z])/)
    .map((sentence) => sentence.trim())
    .filter((sentence) => /^Use\b/.test(sentence));
}
