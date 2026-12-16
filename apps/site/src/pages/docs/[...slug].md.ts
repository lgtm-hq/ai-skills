import type { APIRoute, GetStaticPaths } from "astro";
import { getCollection, type CollectionEntry } from "astro:content";
import { mirrorResponse } from "../../lib/mirror-response";

/** /docs/<id>.md: Markdown mirror of each published doc. */
export const getStaticPaths = (async () => {
  const docs = await getCollection("docs", (doc) => doc.id !== "index");
  return docs.map((doc) => ({ params: { slug: doc.id }, props: { doc } }));
}) satisfies GetStaticPaths;

export const GET: APIRoute<{ doc: CollectionEntry<"docs"> }> = ({ props }) =>
  mirrorResponse(props.doc.filePath, `docs/${props.doc.id}`);
