import type { APIRoute, GetStaticPaths } from "astro";
import { getCollection, type CollectionEntry } from "astro:content";
import { mirrorResponse } from "../../lib/mirror-response";

/** /skills/<id>.md: Markdown mirror of SKILL.md, frontmatter included. */
export const getStaticPaths = (async () => {
  const skills = await getCollection("skills");
  return skills.map((skill) => ({ params: { id: skill.id }, props: { skill } }));
}) satisfies GetStaticPaths;

export const GET: APIRoute<{ skill: CollectionEntry<"skills"> }> = ({ props }) =>
  mirrorResponse(props.skill.filePath, `skills/${props.skill.id}`);
