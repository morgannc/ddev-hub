export const roles = ["Admin", "Viewer"] as const;
export type Role = (typeof roles)[number];
export type Status =
  "running" | "stopped" | "starting" | "stopping" | "degraded" | "missing" | "error";

export const canOperate = (role: Role) => role === "Admin" || role === "Viewer";
export const canAdmin = (role: Role) => role === "Admin";

export type Service = {
  name: string;
  service?: string | undefined;
  status: string;
  health?: string | undefined;
  url?: string | undefined;
  ports: string[];
};

export type Project = {
  name: string;
  path: string;
  type: string;
  cms: string;
  php: string;
  db: string;
  webserver: string;
  status: Status;
  cpu: number;
  ram: number;
  disk: number;
  diskLabel: string;
  containers: number;
  branch: string;
  activity: string;
  activityAt: number;
  tags: string[];
  owner: string;
  url: string;
  mailpitUrl: string;
  docroot: string;
  services: Service[];
  outsideRoot: boolean;
};

export type Job = {
  id: string;
  action: string;
  project: string;
  status: "running" | "queued" | "completed" | "failed" | "cancelled";
  progress: number | null;
  user: string;
  duration: string;
  logs: string[];
};

export type Activity = {
  id: number;
  user: string;
  action: string;
  project: string;
  result: string;
  time: string;
  kind: "success" | "info" | "warning";
};

export const permissions = [
  "View projects",
  "View logs",
  "Start / stop / restart",
  "Manage tags and owner",
  "View jobs",
  "Cancel jobs",
  "Manage users",
  "Manage settings",
  "View audit log",
] as const;

const viewerPermissions = new Set([0, 1, 2, 4]);

export function rolePermission(role: Role, index: number) {
  if (index < 0 || index >= permissions.length) return false;
  return role === "Admin" || viewerPermissions.has(index);
}

export function downloadText(name: string, content: string) {
  const url = URL.createObjectURL(new Blob([content], { type: "text/plain" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

export function pageHead(title: string, description: string) {
  return {
    meta: [
      { title: `${title} · DDEV Hub` },
      { name: "description", content: description },
      { property: "og:title", content: `${title} · DDEV Hub` },
      { property: "og:description", content: description },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary_large_image" },
    ],
  };
}
