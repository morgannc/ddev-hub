import { describe, expect, it } from "vitest";
import { pageHead, permissions, rolePermission, roles } from "./domain";

describe("domain rules", () => {
  it("offers only Admin and Viewer roles", () => {
    expect(roles).toEqual(["Admin", "Viewer"]);
  });

  it("uses the nine real permissions in specification order", () => {
    expect(permissions).toEqual([
      "View projects",
      "View logs",
      "Start / stop / restart",
      "Manage tags and owner",
      "View jobs",
      "Cancel jobs",
      "Manage users",
      "Manage settings",
      "View audit log",
    ]);
  });

  it("gives admins every permission", () => {
    permissions.forEach((_, index) => {
      expect(rolePermission("Admin", index)).toBe(true);
    });
  });

  it("gives viewers only projects, logs, operations, and jobs", () => {
    const allowed = [0, 1, 2, 4];
    permissions.forEach((_, index) => {
      expect(rolePermission("Viewer", index)).toBe(allowed.includes(index));
    });
  });

  it("suffixes page titles with DDEV Hub", () => {
    const head = pageHead("Overview", "Description");
    expect(head.meta[0]).toEqual({ title: "Overview · DDEV Hub" });
    expect(head.meta[2]).toEqual({ property: "og:title", content: "Overview · DDEV Hub" });
  });
});
