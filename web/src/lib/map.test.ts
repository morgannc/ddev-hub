import { describe, expect, it } from "vitest";
import { mapProject } from "./map";
import type { ApiProject } from "./api-types";

function baseProject(overrides: Partial<ApiProject> = {}): ApiProject {
  return {
    name: "alpha",
    approot: "/sites/alpha",
    status: "running",
    self: false,
    outside_root: false,
    cpu_percent: 1.234,
    memory_mb: 12.4,
    disk_bytes: 1_000_000_000,
    disk_label: "1.0 GB",
    type: "php",
    cms: "",
    cms_version: "",
    php_version: "8.3",
    webserver: "nginx-fpm",
    database: "mariadb",
    branch: "main",
    urls: ["https://alpha.ddev.site"],
    mailpit_url: null,
    docroot: "",
    tags: [],
    owner: "",
    last_seen: null,
    ...overrides,
  };
}

describe("mapProject activity", () => {
  it("renders an em dash when no activity is known", () => {
    const project = mapProject(baseProject({ last_activity: null }));
    expect(project.activity).toBe("—");
    expect(project.activityAt).toBe(0);
  });

  it("formats the API last_activity timestamp and keeps it sortable", () => {
    const project = mapProject(baseProject({ last_activity: "2026-11-20T09:00:00+00:00" }));
    expect(project.activity).not.toBe("—");
    expect(project.activityAt).toBe(Date.parse("2026-11-20T09:00:00+00:00"));
  });

  it("treats an invalid timestamp as missing", () => {
    const project = mapProject(baseProject({ last_activity: "not-a-date" }));
    expect(project.activity).toBe("—");
    expect(project.activityAt).toBe(0);
  });
});
