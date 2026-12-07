import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import {
  ArrowDown,
  ArrowRight,
  ArrowUpRight,
  Box,
  Check,
  ChevronRight,
  Clock3,
  Cpu,
  FolderGit2,
  HardDrive,
  MemoryStick,
  RefreshCw,
  TriangleAlert,
  Zap,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { useManager } from "./store";
import { PanelHeader, PageTitle, Select, Empty } from "./common";
import { canOperate } from "@/lib/domain";
import { mapJob } from "@/lib/map";
import { t } from "@/lib/i18n";

const alertLabels: Record<string, string> = {
  "agent.down": "Agent is unreachable",
  "project.degraded": "Project needs attention",
  "project.missing": "Project is missing",
  "host.disk_high": "Disk usage is high",
  "security.ip_filter_disabled": "IP filtering is disabled",
};

const decimal = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 1,
  maximumFractionDigits: 1,
});
const whole = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

export function ResourceChart({
  kind,
  history,
  period = "15 min",
}: {
  kind: "cpu" | "ram";
  history: { time: string; cpu: number; ram: number }[];
  period?: string;
}) {
  const key = kind;
  const color = kind === "cpu" ? "var(--primary)" : "var(--success)";
  const plotted = period === "5 min" ? history.slice(-11) : history;
  return (
    <ResponsiveContainer width="100%" height="100%">
      <AreaChart data={plotted} margin={{ top: 8, right: 10, left: -15, bottom: 0 }}>
        <defs>
          <linearGradient id={`fill-${kind}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.18} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid stroke="var(--border)" strokeDasharray="3 4" vertical={false} />
        <XAxis dataKey="time" axisLine={false} tickLine={false} interval={0} minTickGap={25} />
        <YAxis
          domain={kind === "cpu" ? [0, 60] : [0, 64]}
          ticks={kind === "cpu" ? [0, 20, 40, 60] : [0, 16, 32, 48, 64]}
          tickFormatter={(v) => `${v}${kind === "cpu" ? "%" : " GB"}`}
          axisLine={false}
          tickLine={false}
        />
        <Tooltip
          content={({ active, payload }) =>
            active && payload?.length ? (
              <div className="rounded-md border border-border bg-popover p-2 font-mono text-xs">
                {payload[0]?.value}
                {kind === "cpu" ? "%" : " GB"}
              </div>
            ) : null
          }
        />
        <Area
          type="monotone"
          dataKey={key}
          stroke={color}
          strokeWidth={1.8}
          fill={`url(#fill-${kind})`}
          isAnimationActive={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  );
}
export function ActivityFeed({ full = false }: { full?: boolean }) {
  const { activity } = useManager();
  const items = activity.slice(0, full ? 20 : 5);
  if (!items.length)
    return (
      <Empty
        title="No recent activity"
        description="Team actions will appear here once the API is connected."
      />
    );
  return (
    <div className="activity-list">
      {items.map((a) => (
        <div className="activity-row" key={a.id}>
          <span className={`activity-icon ${a.kind}`}>
            {a.kind === "success" ? <Check size={12} /> : <RefreshCw size={12} />}
          </span>
          <div>
            <p>
              <strong>{t(a.user)}</strong> {t(a.action)}
              {a.project && (
                <>
                  <br />
                  <Link
                    className="mono text-foreground"
                    to="/projects/$name"
                    params={{ name: a.project }}
                  >
                    {t(a.project)}
                  </Link>
                </>
              )}
            </p>
            <small>{t(a.time)}</small>
          </div>
        </div>
      ))}
    </div>
  );
}
export function Dashboard() {
  const { projects, history, jobs, dashboard, hostMetrics, confirm, operate, role } = useManager();
  const queryClient = useQueryClient();
  const [period, setPeriod] = useState("15 min");
  const [sort, setSort] = useState("By memory");
  const kpis = dashboard?.kpis;
  const total = kpis?.total ?? 0;
  const running = kpis?.running ?? 0;
  const stopped = kpis?.stopped ?? 0;
  const degraded = kpis?.degraded ?? 0;
  const missing = kpis?.missing ?? 0;
  const runningProjects = projects.filter((p) => p.status === "running");
  const current = history.at(-1);
  const lastHost = dashboard?.host ?? hostMetrics.at(-1) ?? null;
  const agentConnected = dashboard?.agent_connected ?? false;
  const sourceJobs = dashboard?.running_jobs?.length ? dashboard.running_jobs.map(mapJob) : jobs;
  const activeJobs = sourceJobs.filter((j) => j.status === "running");
  const jobsRunning = dashboard ? (kpis?.jobs_running ?? 0) : activeJobs.length;
  const jobsQueued = dashboard?.kpis.jobs_queued ?? 0;
  const alerts = dashboard?.alerts ?? [];
  const top = [...projects]
    .filter((p) => p.status === "running")
    .sort((a, b) => (sort === "By memory" ? b.ram - a.ram : b.cpu - a.cpu))
    .slice(0, 5);
  const cpu = current?.cpu ?? null;
  const ram = current?.ram ?? null;
  const hostCpu = lastHost?.cpu_percent ?? null;
  const loadAverage = lastHost?.load_average?.[0] ?? null;
  const memoryTotalGb = lastHost ? lastHost.memory_total_bytes / 1e9 : null;
  const memoryUsedGb = lastHost ? lastHost.memory_used_bytes / 1e9 : null;
  const memoryPercent = lastHost?.memory_percent ?? null;
  const disk = lastHost?.disks?.[0] ?? null;
  const diskPercent = disk?.percent ?? null;
  const containers = projects.reduce((sum, project) => sum + project.containers, 0);
  const dashboardUnavailable = !dashboard || !lastHost;

  function refresh() {
    void Promise.all([
      queryClient.invalidateQueries({ queryKey: ["projects"] }),
      queryClient.invalidateQueries({ queryKey: ["jobs"] }),
      queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      queryClient.invalidateQueries({ queryKey: ["metrics"] }),
    ]);
  }

  return (
    <>
      <PageTitle
        title={t("Overview")}
        description={t("Your development environment, at a glance.")}
      >
        <Button variant="outline" size="sm" onClick={refresh}>
          <RefreshCw />
          {t("Refresh")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          disabled={!canOperate(role)}
          onClick={() =>
            confirm(
              "Stop all running projects?",
              `${runningProjects.length} projects will stop. Project files and databases will remain intact.`,
              () =>
                projects
                  .filter((p) => p.status === "running")
                  .forEach((p) => operate(p.name, "Stop")),
            )
          }
        >
          <SquareIcon />
          {t("Stop all")}
        </Button>
      </PageTitle>
      <div className="stats-grid">
        <div className="stat-card">
          <div className="stat-label">
            {t("Projects")}
            <FolderGit2 />
          </div>
          <div className="stat-value">
            {t(running)}
            <small>/ {total}</small>
            <span className="text-success text-xs ml-1">{t("running")}</span>
          </div>
          <div className="meter">
            <div
              className="meter-fill success"
              style={{ width: `${total ? (running / total) * 100 : 0}%` }}
            />
          </div>
          <div className="stat-foot">
            <span>{t(`${stopped} stopped`)}</span>
            <span className="muted">
              {degraded > 0 && t(`${degraded} degraded`)}
              {degraded > 0 && missing > 0 ? " · " : ""}
              {missing > 0 && t(`${missing} missing`)}
            </span>
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">
            {t("Host CPU")}
            <Cpu />
          </div>
          <div className="stat-value">
            {dashboardUnavailable ? "—" : decimal.format(hostCpu ?? 0)}
            <small>%</small>
          </div>
          <div className="meter">
            <div
              className="meter-fill"
              style={{
                width: `${dashboardUnavailable ? 0 : Math.min(100, Math.max(0, hostCpu ?? 0))}%`,
              }}
            />
          </div>
          <div className="stat-foot">
            <span>
              {dashboardUnavailable
                ? "—"
                : `${t("Load average")} ${decimal.format(loadAverage ?? 0)}`}
            </span>
            <span className="muted">
              {dashboardUnavailable ? "—" : `${decimal.format(hostCpu ?? 0)}%`}
            </span>
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">
            {t("Host memory")}
            <MemoryStick />
          </div>
          <div className="stat-value">
            {dashboardUnavailable ? "—" : decimal.format(memoryUsedGb ?? 0)}
            <small>GB</small>
          </div>
          <div className="meter">
            <div
              className="meter-fill"
              style={{
                width: `${dashboardUnavailable ? 0 : Math.min(100, Math.max(0, memoryPercent ?? 0))}%`,
              }}
            />
          </div>
          <div className="stat-foot">
            <span className="mono">
              {dashboardUnavailable
                ? "—"
                : `${decimal.format(memoryUsedGb ?? 0)} / ${decimal.format(memoryTotalGb ?? 0)} GB`}
            </span>
            <span className="muted">
              {dashboardUnavailable ? "—" : `${decimal.format(memoryPercent ?? 0)}%`}
            </span>
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">
            {t("Disk usage")}
            <HardDrive />
          </div>
          <div className="stat-value">
            {dashboardUnavailable || !disk ? "—" : decimal.format(diskPercent ?? 0)}
            <small>%</small>
          </div>
          <div className="meter">
            <div
              className="meter-fill warning"
              style={{
                width: `${dashboardUnavailable || !disk ? 0 : Math.min(100, Math.max(0, diskPercent ?? 0))}%`,
              }}
            />
          </div>
          <div className="stat-foot">
            <span className="mono">{dashboardUnavailable || !disk ? "—" : disk.mount}</span>
            <span className="muted">
              {dashboardUnavailable || !disk ? "—" : `${decimal.format(diskPercent ?? 0)}%`}
            </span>
          </div>
          <div className="stat-foot">
            <span className="mono">
              {dashboardUnavailable || !disk
                ? "—"
                : `${whole.format(disk.used_bytes / 1e9)} / ${whole.format(disk.total_bytes / 1e9)} GB`}
            </span>
            <span>
              {dashboardUnavailable || !disk ? "—" : `${whole.format(disk.free_bytes / 1e9)} GB`}
            </span>
          </div>
        </div>
        <div className="stat-card">
          <div className="stat-label">
            {t("Containers")}
            <Box />
          </div>
          <div className="stat-value">
            {dashboardUnavailable ? "—" : whole.format(containers)}
            <small>{t("running")}</small>
          </div>
          <div className="stat-foot mt-6">
            <span className="flex items-center gap-1">
              <span className="dot" />
              {dashboardUnavailable
                ? "—"
                : containers > 0
                  ? t(`${runningProjects.length} running`)
                  : "—"}
            </span>
            <span>
              <ArrowUpRight size={12} />
            </span>
          </div>
        </div>
      </div>
      <div className="charts-grid">
        {(["cpu", "ram"] as const).map((kind) => (
          <section className="panel" key={kind}>
            <PanelHeader
              title={kind === "cpu" ? t("CPU utilization") : t("Memory usage")}
              icon={kind === "cpu" ? <Cpu /> : <MemoryStick />}
            >
              <Select
                value={period}
                onChange={setPeriod}
                options={["5 min", "15 min"]}
                label={`${kind} chart period`}
              />
            </PanelHeader>
            <div className="chart-stat">
              <strong>
                {dashboardUnavailable
                  ? "—"
                  : kind === "cpu"
                    ? cpu === null
                      ? "—"
                      : `${decimal.format(cpu)}%`
                    : ram === null
                      ? "—"
                      : `${decimal.format(ram)} GB`}
              </strong>
              <span>—</span>
            </div>
            <div className="chart-wrap">
              <ResourceChart kind={kind} history={history} period={period} />
            </div>
            <div className={`chart-footer ${kind}`}>
              <i />
              {dashboardUnavailable ? "—" : t("Host")}
              <span className="ml-auto flex items-center gap-1">
                <span className="dot" />
                {dashboard ? t(agentConnected ? "Live" : "Offline") : "—"}
              </span>
            </div>
          </section>
        ))}
      </div>
      <div className="lower-grid">
        <div className="dashboard-left">
          <section className="panel">
            <PanelHeader title={t("Top consumers")} icon={<Zap />}>
              <Select
                value={sort}
                onChange={setSort}
                options={["By memory", "By CPU"]}
                label={t("Sort top consumers")}
              />
            </PanelHeader>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("Project")}</th>
                    <th>
                      {t("CPU")} <ArrowDown className="inline size-2.5" />
                    </th>
                    <th>{t("Memory")}</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {top.map((p) => (
                    <tr key={p.name}>
                      <td>
                        <div className="project-cell">
                          <span className="project-icon">
                            <FolderGit2 size={14} />
                          </span>
                          <div>
                            <Link to="/projects/$name" params={{ name: p.name }}>
                              {t(p.name)}
                            </Link>
                            <p>
                              {p.type
                                .replace("drupal", "Drupal ")
                                .replace("wordpress", "WordPress")
                                .replace("laravel", "Laravel")}{" "}
                              · PHP {p.php}
                            </p>
                          </div>
                        </div>
                      </td>
                      <td className="mono">
                        {decimal.format(p.cpu)}
                        <span className="muted">%</span>
                      </td>
                      <td className="mono">
                        {whole.format(p.ram)} <span className="muted">{t("MB")}</span>
                      </td>
                      <td>
                        <Link
                          to="/projects/$name"
                          params={{ name: p.name }}
                          aria-label={`${t("View project")} ${p.name}`}
                        >
                          <ChevronRight className="size-3 text-muted-foreground" />
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!top.length && (
                <Empty
                  title={t("No running projects")}
                  description={t("Start a project to see resource usage.")}
                />
              )}
            </div>
            <div className="table-bottom">
              <span>{t(`Showing top 5 of ${runningProjects.length} running projects`)}</span>
              <Link to="/projects" className="link-action">
                {t("View all projects")} <ArrowRight size={12} />
              </Link>
            </div>
          </section>
          <section className="panel">
            <PanelHeader title={t("Running jobs")} icon={<RefreshCw />}>
              <span className="tiny-badge">{t(`${jobsRunning} active`)}</span>
              {jobsQueued > 0 && <span className="tiny-badge">{t(`${jobsQueued} queued`)}</span>}
              <Link to="/jobs" className="link-action">
                {t("View all")} <ArrowRight size={12} />
              </Link>
            </PanelHeader>
            {activeJobs.length ? (
              activeJobs.slice(0, 2).map((j) => (
                <div className="job-item" key={j.id}>
                  <div className="job-heading">
                    <span className="flex items-center gap-2">
                      <RefreshCw size={13} className="text-primary" />
                      {t(j.action)}
                    </span>
                    <span className="mono text-muted-foreground text-xs">
                      {j.progress === null ? "—" : `${j.progress}%`}
                    </span>
                  </div>
                  <p>{t(j.project)}</p>
                  {j.progress !== null && (
                    <div className="meter">
                      <div className="meter-fill" style={{ width: `${j.progress}%` }} />
                    </div>
                  )}
                  <div className="job-meta">
                    <span>
                      {t("Started by")} {t(j.user)}
                    </span>
                    <span>{t(`${j.duration} elapsed`)}</span>
                  </div>
                </div>
              ))
            ) : (
              <div className="px-5 pb-5 text-xs text-muted-foreground flex gap-2 items-center">
                <Check className="size-3 text-success" />
                {t("All jobs completed")}
              </div>
            )}
          </section>
        </div>
        <div className="dashboard-right">
          <section className="panel">
            <PanelHeader title={t("Recent activity")} icon={<Clock3 />}>
              <Link to="/admin/audit" className="text-subtle" aria-label={t("View audit log")}>
                <ArrowUpRight size={14} />
              </Link>
            </PanelHeader>
            <ActivityFeed />
            <div className="table-bottom">
              <Link to="/admin/audit" className="link-action">
                {t("View activity log")} <ArrowRight size={12} />
              </Link>
            </div>
          </section>
          <section className="panel">
            <PanelHeader title={t("Needs attention")} icon={<TriangleAlert />} />
            {!dashboard ? (
              <p className="px-5 pb-5 text-xs text-muted-foreground">
                {t("Dashboard data unavailable")}
              </p>
            ) : alerts.length ? (
              alerts.map((alert, index) => {
                const params = alert.params ?? {};
                const project = typeof params["project"] === "string" ? params["project"] : null;
                const mount = typeof params["mount"] === "string" ? params["mount"] : null;
                const percent = typeof params["percent"] === "number" ? params["percent"] : null;
                return (
                  <div className="alert-item" key={`${alert.code}-${index}`}>
                    <TriangleAlert />
                    <div>
                      <h3>{t(alertLabels[alert.code] ?? "Needs attention")}</h3>
                      {(project || mount) && (
                        <p className="mono">
                          {project ?? mount}
                          {percent !== null ? ` · ${decimal.format(percent)}%` : ""}
                        </p>
                      )}
                    </div>
                  </div>
                );
              })
            ) : !lastHost ? (
              <p className="px-5 pb-5 text-xs text-muted-foreground">
                {t("Dashboard data unavailable")}
              </p>
            ) : (
              <Empty title="No alerts" description="Nothing requires your attention right now." />
            )}
          </section>
        </div>
      </div>
      <footer className="page-footer">
        <span className="mono">
          {dashboardUnavailable
            ? "—"
            : `${t("Host")} · ${decimal.format(hostCpu ?? 0)}% · ${decimal.format(memoryPercent ?? 0)}%`}
        </span>
        <span className="flex items-center gap-1">
          <span className="dot" />
          {dashboard ? t(agentConnected ? "Live" : "Offline") : "—"}
        </span>
      </footer>
    </>
  );
}
function SquareIcon() {
  return (
    <svg
      viewBox="0 0 24 24"
      width="14"
      height="14"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
    >
      <rect x="6" y="6" width="12" height="12" rx="1" />
    </svg>
  );
}
