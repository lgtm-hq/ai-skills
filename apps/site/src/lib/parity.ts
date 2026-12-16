import { z } from "astro/zod";

/** Fields of a docs/parity/evidence record that the matrix reads. */
export const evidenceSchema = z.object({
  host: z.string(),
  interface: z.string(),
  version: z.union([z.string(), z.number()]).nullable().optional(),
  role: z.string(),
  scope: z.string(),
  mode: z.string(),
  state: z.string(),
  checkedOn: z.union([z.string(), z.date()]).optional(),
});

export type Evidence = z.infer<typeof evidenceSchema>;

export interface ParityColumn {
  key: string;
  label: string;
}

/** Matrix columns, keyed by evidence directory. */
export const PARITY_COLUMNS: readonly ParityColumn[] = [
  { key: "claude-code", label: "Claude Code CLI" },
  { key: "codex", label: "Codex CLI" },
  { key: "cursor", label: "Cursor CLI" },
  { key: "cursor/ide/none", label: "Cursor IDE" },
  { key: "cursor/ide/local-plugin-import-disabled", label: "Cursor IDE, local imports off" },
];

/** The seven states from docs/parity/evidence-format.md, best first. */
export const PARITY_STATES = [
  "supported",
  "partial",
  "unverified",
  "platform-unavailable",
  "policy-blocked",
  "source-unportable",
  "adapter-missing",
] as const;

const ROLE_ORDER = ["skill", "instruction", "specialist", "workflow", "lifecycle", "integration"];
const SCOPE_ORDER = ["user", "project"];
const MODE_ORDER = ["native-plugin", "user-explode", "repo-materialize"];

export interface ParityRow {
  scope: string;
  mode: string;
  cells: (string | undefined)[];
}

export interface ParityRoleTable {
  role: string;
  rows: ParityRow[];
}

export interface ParityMatrix {
  columns: readonly ParityColumn[];
  roles: ParityRoleTable[];
  /** Count of each state per column, in PARITY_STATES order. */
  totals: Record<string, number[]>;
}

/** Column key for an evidence id such as `cursor/ide/none/skill-user-native-plugin`. */
export function columnKey(id: string): string {
  return id.split("/").slice(0, -1).join("/");
}

function rank(order: readonly string[], value: string): number {
  const index = order.indexOf(value);
  return index === -1 ? order.length : index;
}

function byOrder(order: readonly string[]) {
  return (a: string, b: string): number => rank(order, a) - rank(order, b) || a.localeCompare(b);
}

/** Build one role table per capability role from evidence records. */
export function buildParityMatrix(
  entries: { id: string; data: Evidence }[],
  columns: readonly ParityColumn[] = PARITY_COLUMNS,
): ParityMatrix {
  const columnIndex = new Map(columns.map((column, index) => [column.key, index]));
  const cells = new Map<string, (string | undefined)[]>();
  const roles = new Set<string>();
  const totals: Record<string, number[]> = Object.fromEntries(
    PARITY_STATES.map((state) => [state, columns.map(() => 0)]),
  );
  for (const { id, data } of entries) {
    const index = columnIndex.get(columnKey(id));
    if (index === undefined) continue;
    const key = `${data.role}|${data.scope}|${data.mode}`;
    const row = cells.get(key) ?? columns.map(() => undefined);
    if (row[index] !== undefined) {
      throw new Error(`duplicate parity evidence for ${key} in ${columnKey(id)}`);
    }
    row[index] = data.state;
    cells.set(key, row);
    roles.add(data.role);
    const counts = totals[data.state];
    if (!counts) throw new Error(`unknown parity state "${data.state}" in ${id}`);
    counts[index] = (counts[index] ?? 0) + 1;
  }
  const keys = [...cells.keys()].map((key) => key.split("|") as [string, string, string]);
  return {
    columns,
    totals,
    roles: [...roles].sort(byOrder(ROLE_ORDER)).map((role) => ({
      role,
      rows: keys
        .filter(([rowRole]) => rowRole === role)
        .sort(
          ([, scopeA, modeA], [, scopeB, modeB]) =>
            byOrder(SCOPE_ORDER)(scopeA, scopeB) || byOrder(MODE_ORDER)(modeA, modeB),
        )
        .map(([, scope, mode]) => ({
          scope,
          mode,
          cells: cells.get(`${role}|${scope}|${mode}`) ?? [],
        })),
    })),
  };
}
