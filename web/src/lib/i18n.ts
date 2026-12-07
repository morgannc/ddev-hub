import { toast as sonner } from "sonner";
import en from "../locales/en.json";
import fr from "../locales/fr.json";
import { frPatterns } from "./i18n-patterns";

export type Language = "EN" | "FR";
let current: Language = "EN";
export function setCurrentLanguage(l: Language) {
  current = l;
}
export function getCurrentLanguage(): Language {
  return current;
}

const dictionaries: Record<Language, Record<string, string>> = { EN: en, FR: fr };

/** Translate an English UI string into the active language; unknown values pass through. */
export function translate(value: string, language: Language): string {
  if (language === "EN") return dictionaries.EN[value] ?? value;
  const exact = dictionaries.FR[value];
  if (exact !== undefined) return exact;
  for (const [pattern, replacement] of frPatterns) {
    if (pattern.test(value))
      return value.replace(pattern, (...args: unknown[]) =>
        replacement.replace(/\$(\d)/g, (_, i: string) => {
          const part = String(args[Number(i)] ?? "");
          return dictionaries.FR[part] ?? part;
        }),
      );
  }
  return value;
}

export function t(value: string): string;
export function t<T>(value: T): T | string;
export function t(value: unknown): unknown {
  return typeof value === "string" ? translate(value, current) : value;
}

type ToastFn = (message: string, data?: Parameters<typeof sonner>[1]) => string | number;
const wrap =
  (fn: ToastFn): ToastFn =>
  (message, data) =>
    fn(t(message), data);
export const toast = Object.assign(wrap(sonner), {
  success: wrap(sonner.success),
  error: wrap(sonner.error),
  info: wrap(sonner.info),
  warning: wrap(sonner.warning),
});
