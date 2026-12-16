import { markdownTitle } from "./markdown-text";

export interface DocLink {
  id: string;
  title: string;
}

export interface DocGroup {
  label: string;
  docs: DocLink[];
}

const DIRECTORY_INDEXES = new Set(["index", "adr", "parity"]);

const GROUPS: { label: string; match: (id: string) => boolean }[] = [
  { label: "Guides", match: (id) => !id.includes("/") && id !== "adr" && id !== "parity" },
  { label: "Host parity", match: (id) => id === "parity" || id.startsWith("parity/") },
  { label: "Decisions", match: (id) => id === "adr" || id.startsWith("adr/") },
];

/** Sidebar groups for the docs collection; directory indexes come first. */
export function groupDocs(docs: { id: string; body?: string }[]): DocGroup[] {
  const links = docs.map((doc) => ({ id: doc.id, title: markdownTitle(doc.body ?? "", doc.id) }));
  const isIndex = (id: string): number => (DIRECTORY_INDEXES.has(id) ? 0 : 1);
  return GROUPS.map((group) => ({
    label: group.label,
    docs: links
      .filter((link) => group.match(link.id))
      .sort((a, b) => isIndex(a.id) - isIndex(b.id) || a.id.localeCompare(b.id)),
  })).filter((group) => group.docs.length > 0);
}
