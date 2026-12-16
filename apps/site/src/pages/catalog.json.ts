import type { APIRoute } from "astro";
import { buildCatalog } from "../lib/catalog-json";
import { loadSiteData } from "../lib/load-site-data";

/** /catalog.json: packages, skills, triggers and vendor pins, schema-validated. */
export const GET: APIRoute = async () =>
  new Response(`${JSON.stringify(buildCatalog(await loadSiteData()), null, 2)}\n`, {
    headers: { "Content-Type": "application/json; charset=utf-8" },
  });
