import { expect, test } from "bun:test";
import { Ajv2020 } from "ajv/dist/2020.js";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { parse } from "yaml";

import matrix from "../data/parity.json" with { type: "json" };
import schema from "../data/schema/parity.schema.json" with { type: "json" };
import { hostIds } from "../lib/adapters/hosts.ts";
import { ADAPTERS } from "../lib/adapters/index.ts";
import { MODES, ROLES, SCOPES } from "../lib/adapters/types.ts";
import { CHECKOUT_ROOT } from "../lib/paths.ts";

test("the published schema covers source cells and generated runtime data", () => {
  const validate = new Ajv2020({ strictRequired: false, strictTypes: false }).compile(schema);
  const source = parse(readFileSync(join(CHECKOUT_ROOT, "docs/parity/matrix.yaml"), "utf8"));
  expect(validate(source)).toBe(true);
  expect(validate(matrix)).toBe(true);
});

test("registered delivery routes and qualified evidence agree in both directions", () => {
  const available = new Set<string>();
  for (const host of hostIds()) {
    for (const mode of MODES) {
      const adapter = ADAPTERS.forHost(host, mode);
      if (!adapter) continue;
      for (const scope of SCOPES) {
        for (const role of ROLES) {
          const report = adapter.support({ host, mode, role, scope, localSource: true });
          const key = [report.host, report.role, report.mode, report.scope].join("/");
          const matches = matrix.cells.filter(
            (cell) => [cell.host, cell.role, cell.mode, cell.scope].join("/") === key,
          );
          if (report.route === "available") {
            available.add(key);
            expect(matches.length, key).toBeGreaterThan(0);
          }
          if (report.state === "supported" || report.state === "partial") {
            expect(
              matches.some((cell) => cell.state === report.state),
              key,
            ).toBe(true);
          }
        }
      }
    }
  }
  for (const cell of matrix.cells) {
    const key = [cell.host, cell.role, cell.mode, cell.scope].join("/");
    if (cell.state === "supported" || cell.state === "partial") {
      expect(available.has(key), key).toBe(true);
    }
    if (cell.state === "adapter-missing") expect(available.has(key), key).toBe(false);
  }
});
