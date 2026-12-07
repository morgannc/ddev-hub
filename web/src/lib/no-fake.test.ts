import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const here = path.dirname(fileURLToPath(import.meta.url));
const srcRoot = path.resolve(here, "..");

function walk(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return walk(full);
    return /\.(ts|tsx)$/.test(entry.name) ? [full] : [];
  });
}

function isTestFile(file: string): boolean {
  return /\.(test|spec)\.(ts|tsx)$/.test(file);
}

function lineAt(text: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index; i++) if (text[i] === "\n") line++;
  return line;
}

const managerFiles = walk(path.join(srcRoot, "components", "manager"));
const files = [...managerFiles, path.join(srcRoot, "lib", "map.ts")].filter(
  (file) => !isTestFile(file),
);

const forbidden = /Math\.sin|Math\.random|progress:\s*50|FIXME fake/g;

describe("no fake manager data", () => {
  it("contains no generated or fixed dashboard, progress or metadata values", () => {
    const failures: string[] = [];
    for (const file of files) {
      const text = fs.readFileSync(file, "utf8");
      const relative = path.relative(process.cwd(), file);
      for (const match of text.matchAll(forbidden)) {
        failures.push(`${relative}:${lineAt(text, match.index ?? 0)}: ${match[0]}`);
      }
    }
    expect(failures).toEqual([]);
  });
});
