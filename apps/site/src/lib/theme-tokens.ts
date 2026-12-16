/**
 * Site colour tokens derived from @lgtm-hq/turbo-themes flavors.
 *
 * Each site token maps one TurboThemes token onto the surfaces the site really
 * paints it on. A text colour keeps its palette value when it already reaches
 * the target on every surface, and otherwise moves the shortest distance toward
 * black or white that does. The TurboThemes token contract is unchanged.
 */

/** Light default first; the dark flavor follows the system preference. */
export const SITE_THEMES = [
  { id: "github-light", label: "Light", appearance: "light" },
  { id: "catppuccin-mocha", label: "Dark", appearance: "dark" },
] as const;

/** Minimum contrast for text (WCAG AA is 4.5:1; the site keeps a margin). */
export const TEXT_CONTRAST = 4.6;
/** Minimum contrast for control boundaries (WCAG 1.4.11 non-text contrast). */
export const UI_CONTRAST = 3;

function channels(hex: string): [number, number, number] {
  if (!/^#[\da-f]{6}$/i.test(hex)) throw new Error(`Expected an opaque #rrggbb colour: ${hex}`);
  return [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16)) as [
    number,
    number,
    number,
  ];
}

function luminance(hex: string): number {
  const [r, g, b] = channels(hex).map((value) => {
    const channel = value / 255;
    return channel <= 0.04045 ? channel / 12.92 : ((channel + 0.055) / 1.055) ** 2.4;
  }) as [number, number, number];
  return r * 0.2126 + g * 0.7152 + b * 0.0722;
}

/** WCAG 2 contrast ratio between two opaque colours. */
export function contrast(foreground: string, background: string): number {
  const a = luminance(foreground);
  const b = luminance(background);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

/**
 * Keep `ink` if it passes on every background; otherwise mix it toward black
 * or white, whichever passes in fewer steps.
 */
export function readableInk(ink: string, backgrounds: string[], minimum = TEXT_CONTRAST): string {
  const passes = (candidate: string): boolean =>
    backgrounds.every((background) => contrast(candidate, background) >= minimum);
  if (passes(ink)) return ink.toLowerCase();
  const start = channels(ink);
  const found: { ink: string; step: number }[] = [];
  for (const endpoint of [0, 255]) {
    for (let step = 1; step <= 255; step++) {
      const candidate = `#${start
        .map((value) =>
          Math.round(value + ((endpoint - value) * step) / 255)
            .toString(16)
            .padStart(2, "0"),
        )
        .join("")}`;
      if (passes(candidate)) {
        found.push({ ink: candidate, step });
        break;
      }
    }
  }
  found.sort((a, b) => a.step - b.step);
  const best = found[0];
  if (!best) throw new Error(`No readable ink for ${ink} on ${backgrounds.join(", ")}`);
  return best.ink;
}

/** Read `--turbo-*` colour declarations from a TurboThemes flavor stylesheet. */
export function readTurboTokens(css: string): Record<string, string> {
  return Object.fromEntries(
    [...css.matchAll(/--turbo-([\w-]+):\s*(#[\da-f]{6})\s*;/gi)].map(([, name, value]) => [
      name ?? "",
      (value ?? "").toLowerCase(),
    ]),
  );
}

export interface ContrastPair {
  /** Site token that carries the foreground. */
  token: string;
  foreground: string;
  background: string;
  minimum: number;
}

/** Derive site tokens and the foreground/background pairs they must satisfy. */
export function siteTokens(turbo: Record<string, string>): {
  tokens: Record<string, string>;
  pairs: ContrastPair[];
} {
  const t = (name: string): string => {
    const value = turbo[name];
    if (!value) throw new Error(`TurboThemes token --turbo-${name} is missing`);
    return value;
  };
  const page = [t("bg-base"), t("bg-surface"), t("card-bg")];
  const pairs: ContrastPair[] = [];
  const tokens: Record<string, string> = {
    bg: t("bg-base"),
    surface: t("bg-surface"),
    card: t("card-bg"),
    border: t("border-default"),
    accent: t("brand-primary"),
    "code-bg": t("code-inline-bg"),
    "pre-bg": t("syntax-bg"),
    "thead-bg": t("table-thead-bg"),
    "selection-bg": t("selection-bg"),
  };
  const ink = (
    token: string,
    value: string,
    backgrounds: string[],
    minimum = TEXT_CONTRAST,
  ): void => {
    const foreground = readableInk(value, backgrounds, minimum);
    tokens[token] = foreground;
    for (const background of backgrounds) {
      pairs.push({ token, foreground, background, minimum });
    }
  };
  ink("text", t("text-primary"), page);
  ink("muted", t("text-secondary"), page);
  ink("link", t("link-default"), page);
  ink("h1", t("heading-h1"), page);
  ink("h2", t("heading-h2"), page);
  ink("h3", t("heading-h3"), page);
  ink("success", t("state-success"), page);
  ink("warning", t("state-warning"), page);
  ink("danger", t("state-danger"), page);
  ink("info", t("state-info"), page);
  ink("accent-ink", t("brand-primary-text"), [t("brand-primary")]);
  ink("code-fg", t("code-inline-fg"), [t("code-inline-bg")]);
  ink("thead-fg", t("table-header-fg"), [t("table-thead-bg")]);
  ink("selection-fg", t("selection-fg"), [t("selection-bg")]);
  ink("control-border", t("border-default"), [t("bg-base"), t("bg-surface")], UI_CONTRAST);
  for (const name of Object.keys(turbo)) {
    if (name.startsWith("syntax-") && name !== "syntax-bg") {
      ink(name, t(name), [t("syntax-bg")]);
    }
  }
  return { tokens, pairs };
}

function declarations(tokens: Record<string, string>, indent: string): string {
  return Object.entries(tokens)
    .map(([name, value]) => `${indent}--site-${name}: ${value};`)
    .join("\n");
}

/**
 * Stylesheet for both site themes. With no stored choice the page follows the
 * system colour scheme; `data-theme` on <html> records an explicit choice.
 */
export function themeStylesheet(themes: {
  light: Record<string, string>;
  dark: Record<string, string>;
}): string {
  const [lightTheme, darkTheme] = SITE_THEMES;
  const light = siteTokens(themes.light).tokens;
  const dark = siteTokens(themes.dark).tokens;
  return [
    "/* Generated by scripts/build-theme.ts from @lgtm-hq/turbo-themes. Do not edit. */",
    `:root,\n:root[data-theme='${lightTheme.id}'] {\n  color-scheme: light;\n${declarations(light, "  ")}\n}`,
    `:root[data-theme='${darkTheme.id}'] {\n  color-scheme: dark;\n${declarations(dark, "  ")}\n}`,
    `@media (prefers-color-scheme: dark) {\n  :root:not([data-theme]) {\n    color-scheme: dark;\n${declarations(dark, "    ")}\n  }\n}`,
    "",
  ].join("\n\n");
}
