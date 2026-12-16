import type { APIRoute } from "astro";
import { llmsTxt } from "../lib/agent-docs";
import { loadSiteData } from "../lib/load-site-data";

/** /llms.txt: the agent router, generated from the repository catalogs. */
export const GET: APIRoute = async () =>
  new Response(llmsTxt(await loadSiteData()), {
    headers: { "Content-Type": "text/plain; charset=utf-8" },
  });
