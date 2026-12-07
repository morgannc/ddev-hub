import { describe, expect, it } from "vitest";
import { translate } from "./i18n";

describe("translate", () => {
  it("keeps English unchanged using the English dictionary", () => {
    expect(translate("Projects", "EN")).toBe("Projects");
    expect(translate("Page not found", "EN")).toBe("Page not found");
  });
  it("translates known strings into French", () => {
    expect(translate("Projects", "FR")).toBe("Projets");
    expect(translate("Page not found", "FR")).toBe("Page introuvable");
  });
  it("translates dynamic strings and their parts", () => {
    expect(translate("Start project", "FR")).toBe("Démarrer le projet");
    expect(translate("12 min ago", "FR")).toBe("il y a 12 min");
  });
  it("passes unknown values through", () => {
    expect(translate("unknown-project", "EN")).toBe("unknown-project");
    expect(translate("unknown-project", "FR")).toBe("unknown-project");
  });
});
