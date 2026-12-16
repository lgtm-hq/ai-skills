/**
 * Write src/styles/generated/theme.css from the installed TurboThemes flavors,
 * and collect the self-hosted font licences for the published site.
 *
 * Run with `bun scripts/build-theme.ts` from apps/site.
 */
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { SITE_THEMES, readTurboTokens, themeStylesheet } from "../src/lib/theme-tokens";

const siteDir = fileURLToPath(new URL("..", import.meta.url));
const turboRoot = join(siteDir, "node_modules", "@lgtm-hq", "turbo-themes");

/** Path of a TurboThemes flavor stylesheet in the installed package. */
export function flavorStylesheet(id: string): string {
  return join(turboRoot, "packages", "css", "dist", "themes", `${id}.css`);
}

function flavorTokens(id: string): Record<string, string> {
  return readTurboTokens(readFileSync(flavorStylesheet(id), "utf8"));
}

function main(): void {
  const [light, dark] = SITE_THEMES;
  const outDir = join(siteDir, "src", "styles", "generated");
  mkdirSync(outDir, { recursive: true });
  writeFileSync(
    join(outDir, "theme.css"),
    themeStylesheet({ light: flavorTokens(light.id), dark: flavorTokens(dark.id) }),
  );

  const licences = ["sora", "jetbrains-mono"].map((font) => {
    const file = join(siteDir, "node_modules", "@fontsource-variable", font, "LICENSE");
    return `@fontsource-variable/${font}\n\n${readFileSync(file, "utf8").trim()}`;
  });
  mkdirSync(join(siteDir, "public"), { recursive: true });
  writeFileSync(join(siteDir, "public", "font-licenses.txt"), `${licences.join("\n\n")}\n`);

  console.log(`Wrote theme tokens for ${SITE_THEMES.map((theme) => theme.id).join(", ")}`);
}

if (import.meta.main) main();
