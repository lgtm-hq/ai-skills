import { readFile } from "node:fs/promises";
import path from "node:path";
import { rewriteMirrorLinks, siteRepoRoot } from "./markdown-mirror";

/**
 * Build the Markdown mirror response for a content entry. The text is the
 * source file as committed, frontmatter included, with only relative link
 * targets rewritten so they resolve from the mirror's own URL.
 */
export async function mirrorResponse(filePath: string | undefined, id: string): Promise<Response> {
  if (!filePath) throw new Error(`${id} has no source file`);
  const sourceFile = path.resolve(process.cwd(), filePath);
  const markdown = await readFile(sourceFile, "utf8");
  const body = rewriteMirrorLinks(markdown, sourceFile, {
    base: import.meta.env.BASE_URL,
    repoRoot: siteRepoRoot(),
  });
  return new Response(body, { headers: { "Content-Type": "text/markdown; charset=utf-8" } });
}
