import type { APIRoute } from "astro";
import { catalogJsonSchema } from "../lib/catalog-json";

/** /catalog.schema.json: JSON Schema for /catalog.json. */
export const GET: APIRoute = () =>
  new Response(`${JSON.stringify(catalogJsonSchema(), null, 2)}\n`, {
    headers: { "Content-Type": "application/schema+json; charset=utf-8" },
  });
