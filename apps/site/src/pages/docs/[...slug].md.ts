import type { APIRoute, GetStaticPaths } from "astro";
import { getCollection, type CollectionEntry } from "astro:content";

/** /docs/<id>.md: raw Markdown mirror of each published doc, byte for byte. */
export const getStaticPaths = (async () => {
  const docs = await getCollection("docs", (doc) => doc.id !== "index");
  return docs.map((doc) => ({ params: { slug: doc.id }, props: { doc } }));
}) satisfies GetStaticPaths;

export const GET: APIRoute<{ doc: CollectionEntry<"docs"> }> = ({ props }) =>
  new Response(props.doc.body ?? "", {
    headers: { "Content-Type": "text/markdown; charset=utf-8" },
  });
