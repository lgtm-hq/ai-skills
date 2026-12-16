import type { APIRoute } from "astro";
import { getEntry } from "astro:content";
import { mirrorResponse } from "../lib/mirror-response";

/** /docs.md: Markdown mirror of the docs index (docs/README.md). */
export const GET: APIRoute = async () => {
  const doc = await getEntry("docs", "index");
  if (!doc) throw new Error("docs/README.md is missing");
  return mirrorResponse(doc.filePath, "docs/README.md");
};
