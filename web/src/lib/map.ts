import type { Activity, Job, Project, Status } from "./domain";
import type { ApiAuditEntry, ApiHostPoint, ApiJob, ApiProject, ApiProjectPoint } from "./api-types";

const projectStatus: Record<string, Status> = {
  running: "running",
  starting: "starting",
  stopping: "stopping",
  stopped: "stopped",
  degraded: "degraded",
  missing: "missing",
};

function mapStatus(status: string): Status {
  return projectStatus[status] ?? "error";
}

function round(value: number, digits: number): number {
  const factor = 10 ** digits;
  return Math.round(value * factor) / factor;
}

export function formatActivity(value: string | null | undefined): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function activityTimestamp(value: string | null | undefined): number {
  if (!value) return 0;
  const time = Date.parse(value);
  return Number.isNaN(time) ? 0 : time;
}

function countContainers(project: ApiProject): number {
  if (typeof project.container_count === "number") return project.container_count;
  return (project.services ?? []).filter((service) => service.status === "running").length;
}

export function mapProject(project: ApiProject): Project {
  return {
    name: project.name,
    path: project.approot,
    type: project.type,
    cms: `${project.cms} ${project.cms_version}`.trim(),
    php: project.php_version,
    db: project.database,
    webserver: project.webserver,
    status: mapStatus(project.status),
    cpu: round(project.cpu_percent ?? 0, 1),
    ram: Math.round(project.memory_mb ?? 0),
    disk: round((project.disk_bytes ?? 0) / 1e9, 1),
    diskLabel: project.disk_label || "—",
    containers: countContainers(project),
    branch: project.branch,
    activity: formatActivity(project.last_activity),
    activityAt: activityTimestamp(project.last_activity),
    tags: project.tags ?? [],
    owner: project.owner ?? "",
    url: project.urls?.[0] ?? "",
    mailpitUrl: project.mailpit_url ?? "",
    docroot: project.docroot ?? "",
    services: (project.services ?? []).map((service) => ({
      name: service.name,
      service: service.service ?? undefined,
      status: service.status ?? "unknown",
      health: service.health ?? undefined,
      url: service.url ?? undefined,
      ports: service.ports ?? [],
    })),
    outsideRoot: Boolean(project.outside_root),
  };
}

function formatDuration(startedAt: string | null, finishedAt: string | null): string {
  if (!startedAt || !finishedAt) return "—";
  const start = Date.parse(startedAt);
  const end = Date.parse(finishedAt);
  if (Number.isNaN(start) || Number.isNaN(end)) return "—";
  const seconds = Math.max(0, Math.round((end - start) / 1000));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}

export function mapJob(job: ApiJob): Job {
  const status: Job["status"] =
    job.status === "success"
      ? "completed"
      : job.status === "cancelled"
        ? "cancelled"
        : job.status === "running"
          ? "running"
          : job.status === "queued"
            ? "queued"
            : "failed";
  const progress =
    status === "completed" ? 100 : status === "failed" || status === "cancelled" ? 0 : null;
  return {
    id: job.id,
    action: job.type,
    project: job.project,
    status,
    progress,
    user: "—",
    duration: formatDuration(job.started_at, job.finished_at),
    logs: [],
  };
}

function auditKind(result: string): Activity["kind"] {
  if (result === "success") return "success";
  if (result === "failure" || result === "rate_limited") return "warning";
  return "info";
}

export function mapAuditEntry(entry: ApiAuditEntry): Activity {
  return {
    id: entry.id,
    user: entry.user_email || "—",
    action: entry.action,
    project: entry.target,
    result: entry.result,
    time: new Date(entry.at).toLocaleString(),
    kind: auditKind(entry.result),
  };
}

function clock(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  const pad = (part: number) => String(part).padStart(2, "0");
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export function mapHostHistory(points: ApiHostPoint[]) {
  return points.map((point) => ({
    time: clock(point.timestamp),
    cpu: point.cpu_percent,
    ram: point.memory_used_bytes / 1e9,
  }));
}

export function mapProjectHistory(points: ApiProjectPoint[]) {
  return points.map((point, index) => ({
    time: point.timestamp ? clock(point.timestamp) : String(index + 1),
    cpu: point.cpu_percent,
    ram: point.memory_mb / 1024,
  }));
}

export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const first = parts[0] ?? "";
  if (!first) return "—";
  if (parts.length === 1) return first.slice(0, 2).toUpperCase();
  return `${first.charAt(0)}${(parts[1] ?? "").charAt(0)}`.toUpperCase();
}
