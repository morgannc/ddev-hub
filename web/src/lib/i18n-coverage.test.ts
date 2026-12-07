import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const here = path.dirname(fileURLToPath(import.meta.url));
const srcRoot = path.resolve(here, "..");

function walk(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return walk(full);
    return full.endsWith(".tsx") ? [full] : [];
  });
}

function isTestFile(file: string): boolean {
  return /\.(test|spec)\.tsx$/.test(file);
}

function lineAt(text: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index; i++) if (text[i] === "\n") line++;
  return line;
}

const doubleQuoted = /\bt\(\s*"((?:[^"\\]|\\.)*)"\s*\)/g;
const singleQuoted = /\bt\(\s*'((?:[^'\\]|\\.)*)'\s*\)/g;

function literalKeys(file: string): { key: string; location: string }[] {
  const text = fs.readFileSync(file, "utf8");
  const relative = path.relative(process.cwd(), file);
  const found: { key: string; location: string }[] = [];
  for (const pattern of [doubleQuoted, singleQuoted]) {
    pattern.lastIndex = 0;
    for (const match of text.matchAll(pattern)) {
      found.push({
        key: match[1] ?? "",
        location: `${relative}:${lineAt(text, match.index ?? 0)}`,
      });
    }
  }
  return found;
}

const sourceFiles = walk(srcRoot).filter((file) => !isTestFile(file));
const scannedFiles = ["components/manager", "routes"].flatMap((dir) =>
  walk(path.join(srcRoot, dir)).filter((file) => !isTestFile(file)),
);

const jsxText = />\s*[A-Za-z][^<>{}\n]{11,}\s*</g;
const allowedHardcodedText = new Set(["DDEV Hub"]);

describe("i18n coverage", () => {
  it("keeps en.json and fr.json in sync with no empty values", () => {
    expect(Object.keys(en).sort()).toEqual(Object.keys(fr).sort());
    const empty = [...Object.entries(en), ...Object.entries(fr)]
      .filter(([, value]) => value.trim() === "")
      .map(([key]) => key);
    expect(empty).toEqual([]);
  });

  it("defines every literal t() key used by components and routes", () => {
    const failures: string[] = [];
    for (const file of sourceFiles) {
      for (const { key, location } of literalKeys(file)) {
        if (!(key in en) || !(key in fr)) {
          const missing = [!(key in en) && "en.json", !(key in fr) && "fr.json"]
            .filter(Boolean)
            .join(", ");
          failures.push(`${location}: missing "${key}" in ${missing}`);
        }
      }
    }
    expect(failures).toEqual([]);
  });

  it("wraps obvious JSX text nodes in t()", () => {
    const failures: string[] = [];
    for (const file of scannedFiles) {
      const text = fs.readFileSync(file, "utf8");
      const relative = path.relative(process.cwd(), file);
      text.split("\n").forEach((line, index) => {
        for (const match of line.matchAll(jsxText)) {
          const value = match[0].replace(/^>\s*/, "").replace(/\s*<$/, "");
          if (allowedHardcodedText.has(value)) continue;
          failures.push(`${relative}:${index + 1}: hardcoded text "${value}"`);
        }
      });
    }
    expect(failures).toEqual([]);
  });
});
