import type { APIRoute } from "astro";
import { getEntry } from "astro:content";

/** /docs.md: raw Markdown mirror of the docs index (docs/README.md). */
export const GET: APIRoute = async () => {
  const doc = await getEntry("docs", "index");
  if (!doc) throw new Error("docs/README.md is missing");
  return new Response(doc.body ?? "", {
    headers: { "Content-Type": "text/markdown; charset=utf-8" },
  });
};
