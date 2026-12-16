/**
 * Token budgets for agent-facing artifacts.
 *
 * Estimate: one token per four characters, rounded up. This is the common
 * approximation for English prose and code with BPE tokenizers; it avoids a
 * tokenizer dependency and slightly overestimates Markdown-heavy text, so the
 * budgets err on the safe side.
 */
export function estimateTokens(text: string): number {
  return Math.ceil(text.length / 4);
}

/** Ceilings enforced by scripts/verify-agent-artifacts.ts. */
export const TOKEN_BUDGETS = {
  "llms.txt": 2_000,
  "llms/adopt.txt": 15_000,
} as const;
