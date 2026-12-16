import type { APIRoute } from "astro";
import { adoptTxt } from "../../lib/agent-docs";
import { loadSiteData } from "../../lib/load-site-data";

/** /llms/adopt.txt: the single-fetch adoption packet. */
export const GET: APIRoute = async () =>
  new Response(adoptTxt(await loadSiteData()), {
    headers: { "Content-Type": "text/plain; charset=utf-8" },
  });
