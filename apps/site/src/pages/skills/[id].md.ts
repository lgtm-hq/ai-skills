import { readFile } from "node:fs/promises";
import type { APIRoute, GetStaticPaths } from "astro";
import { getCollection, type CollectionEntry } from "astro:content";

/** /skills/<id>.md: raw SKILL.md, frontmatter included, byte for byte. */
export const getStaticPaths = (async () => {
  const skills = await getCollection("skills");
  return skills.map((skill) => ({ params: { id: skill.id }, props: { skill } }));
}) satisfies GetStaticPaths;

export const GET: APIRoute<{ skill: CollectionEntry<"skills"> }> = async ({ props }) => {
  const { filePath } = props.skill;
  if (!filePath) throw new Error(`skills/${props.skill.id} has no source file`);
  return new Response(await readFile(filePath, "utf8"), {
    headers: { "Content-Type": "text/markdown; charset=utf-8" },
  });
};
