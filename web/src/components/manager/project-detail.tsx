import { t, toast } from "@/lib/i18n";
import { useEffect, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  Check,
  Download,
  ExternalLink,
  FolderGit2,
  HardDrive,
  RefreshCw,
  Search,
  Tag,
  Terminal,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Switch } from "@/components/ui/switch";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import {
  PageTitle,
  StatusBadge,
  ProjectActions,
  PanelHeader,
  Select,
  CopyButton,
  Empty,
  Field,
} from "./common";
import { useManager } from "./store";
import { ResourceChart } from "./dashboard";
import { canAdmin, downloadText } from "@/lib/domain";
import { apiFetch } from "@/lib/api";
import type { ProjectActivityResponse, ProjectMetricsResponse } from "@/lib/api-types";
import { mapAuditEntry, mapJob, mapProjectHistory } from "@/lib/map";
const tabs = ["Overview", "Resources", "Logs", "Activity"];
export function ProjectDetail({
  name,
  tab,
  changeTab,
}: {
  name: string;
  tab: string;
  changeTab: (tab: string) => void;
}) {
  const { projects, role } = useManager();
  const queryClient = useQueryClient();
  const project = projects.find((p) => p.name === name);
  const [service, setService] = useState("web");
  const [follow, setFollow] = useState(true);
  const [logSearch, setLogSearch] = useState("");
  const [logLines, setLogLines] = useState<string[]>([]);
  const [metaOpen, setMetaOpen] = useState(false);
  const [tagsValue, setTagsValue] = useState("");
  const [ownerValue, setOwnerValue] = useState("");
  const [metaError, setMetaError] = useState<string | null>(null);
  const [metaSaving, setMetaSaving] = useState(false);
  const activeTab = tabs.includes(tab) ? tab : "Overview";
  const serviceOptions = project?.services.length
    ? Array.from(new Set(project.services.map((s) => s.service || s.name)))
    : ["web"];
  const activeService = serviceOptions.includes(service) ? service : (serviceOptions[0] ?? "web");
  const hasProject = Boolean(project);

  const metricsQuery = useQuery({
    queryKey: ["project", name, "metrics"],
    queryFn: () =>
      apiFetch<ProjectMetricsResponse>(
        `/api/projects/${encodeURIComponent(name)}/metrics?range=15m`,
      ),
    enabled: Boolean(project),
    refetchInterval: 15_000,
  });
  const activityQuery = useQuery({
    queryKey: ["project", name, "activity"],
    queryFn: () =>
      apiFetch<ProjectActivityResponse>(`/api/projects/${encodeURIComponent(name)}/activity`),
    enabled: Boolean(project),
    refetchInterval: 30_000,
  });

  useEffect(() => {
    if (activeTab !== "Logs" || !follow || !hasProject || typeof EventSource === "undefined")
      return;
    setLogLines([]);
    const source = new EventSource(
      `/api/projects/${encodeURIComponent(name)}/logs?service=${encodeURIComponent(activeService)}&tail=200`,
      { withCredentials: true },
    );
    const handleLog = (event: MessageEvent<string>) => {
      setLogLines((lines) => [...lines, event.data]);
    };
    const handleEnd = () => {
      source.close();
    };
    source.addEventListener("log", handleLog as EventListener);
    source.addEventListener("end", handleEnd as EventListener);
    source.onerror = () => {};
    return () => {
      source.removeEventListener("log", handleLog as EventListener);
      source.removeEventListener("end", handleEnd as EventListener);
      source.close();
    };
  }, [activeTab, activeService, follow, hasProject, name]);

  if (!project)
    return (
      <Empty
        title={t("Project not found")}
        description={t("This project is not in the detected registry.")}
      />
    );

  function openMetaDialog() {
    setTagsValue(project?.tags.join(", ") ?? "");
    setOwnerValue(project?.owner ?? "");
    setMetaError(null);
    setMetaOpen(true);
  }

  async function submitMeta(event: React.FormEvent) {
    event.preventDefault();
    if (!project) return;
    const tags = [
      ...new Set(
        tagsValue
          .split(",")
          .map((value) => value.trim())
          .filter(Boolean),
      ),
    ];
    if (tags.length > 20) {
      setMetaError(t("A project can have at most 20 tags."));
      return;
    }
    if (tags.some((tag) => tag.length < 1 || tag.length > 32)) {
      setMetaError(t("Tag must be 1 to 32 characters."));
      return;
    }
    const owner = ownerValue.trim();
    if (owner.length > 120) {
      setMetaError(t("Owner must be 120 characters or fewer."));
      return;
    }
    setMetaError(null);
    setMetaSaving(true);
    try {
      await apiFetch(`/api/projects/${encodeURIComponent(name)}/meta`, {
        method: "PUT",
        json: { tags, owner },
      });
      toast.success("Metadata updated");
      setMetaOpen(false);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["project", name] }),
      ]);
    } catch {
      toast.error("Unable to update metadata");
    } finally {
      setMetaSaving(false);
    }
  }

  const visibleLogs = logLines.filter((l) => l.toLowerCase().includes(logSearch.toLowerCase()));
  const history = metricsQuery.isError ? [] : mapProjectHistory(metricsQuery.data?.points ?? []);
  const points = metricsQuery.isError ? [] : (metricsQuery.data?.points ?? []);
  const latest = points[points.length - 1];
  const cpuValue = latest ? latest.cpu_percent : project.cpu;
  const ramValue = latest ? latest.memory_mb : project.ram;
  const audits = activityQuery.isError ? [] : (activityQuery.data?.audit ?? []).map(mapAuditEntry);
  const projectJobs = activityQuery.isError ? [] : (activityQuery.data?.jobs ?? []).map(mapJob);
  return (
    <>
      <div className="eyebrow">
        <Link to="/projects" className="link-action">
          {t("Projects")}
        </Link>
        <span className="mx-2">/</span>
        {t(name)}
      </div>
      <PageTitle title={name} description={project.path}>
        <StatusBadge status={project.status} />
        {canAdmin(role) && (
          <Button variant="outline" size="sm" onClick={openMetaDialog}>
            <Tag />
            {t("Edit tags")}
          </Button>
        )}
        <ProjectActions project={project} disabled={project.outsideRoot} />
        <Button size="sm" asChild>
          <a href={project.url} target="_blank" rel="noreferrer">
            <ExternalLink />
            {t("Open site")}
          </a>
        </Button>
      </PageTitle>
      <div className="project-url mb-5">
        <a href={project.url} target="_blank" rel="noreferrer">
          {t(project.url)}
        </a>
        <CopyButton value={project.url} />
      </div>
      <div className="tabs-bar">
        {tabs.map((tk) => (
          <Button
            variant="ghost"
            className={`tab-button ${activeTab === tk ? "active" : ""}`}
            key={tk}
            onClick={() => changeTab(tk)}
          >
            {t(tk)}
          </Button>
        ))}
      </div>
      {activeTab === "Overview" && (
        <div className="detail-grid">
          <section className="panel">
            <PanelHeader title={t("Project configuration")} icon={<FolderGit2 />} />
            <dl className="info-grid">
              <div className="full">
                <dt>{t("App root")}</dt>
                <dd className="mono">{t(project.path)}</dd>
              </div>
              {[
                ["Project type", `${project.type} · ${project.cms}`],
                ["PHP version", project.php],
                ["Webserver", project.webserver],
                ["Database", project.db],
                ["Git branch", project.branch],
                ["Owner", project.owner || "—"],
                ["Docroot", project.docroot || "—"],
              ].map(([label, value]) => (
                <div key={label}>
                  <dt>{t(label)}</dt>
                  <dd className="mono">{t(value)}</dd>
                </div>
              ))}
              <div>
                <dt>{t("Tags")}</dt>
                <dd>
                  {project.tags.map((tk) => (
                    <span key={tk} className="tag mr-1">
                      {t(tk)}
                    </span>
                  ))}
                </dd>
              </div>
            </dl>
          </section>
          <section className="panel">
            <PanelHeader title={t("URLs & services")} icon={<ExternalLink />} />
            <div className="px-5 pb-4">
              {project.url && (
                <div className="setting-row">
                  <div>
                    <strong>{t("Website")}</strong>
                    <p>
                      <a
                        className="text-primary mono"
                        href={project.url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {project.url.replace("https://", "")}
                      </a>
                    </p>
                  </div>
                  <CopyButton value={project.url} />
                </div>
              )}
              {project.mailpitUrl && (
                <div className="setting-row">
                  <div>
                    <strong>{t("Mailpit")}</strong>
                    <p>
                      <a
                        className="text-primary mono"
                        href={project.mailpitUrl}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {project.mailpitUrl.replace("https://", "")}
                      </a>
                    </p>
                  </div>
                  <CopyButton value={project.mailpitUrl} />
                </div>
              )}
              {project.services.map((item) => (
                <div className="setting-row" key={item.name}>
                  <div>
                    <strong>{t(item.name)}</strong>
                    <p className="mono">
                      {t(item.status)}
                      {item.health ? ` · ${t(item.health)}` : ""}
                    </p>
                    {item.url && (
                      <p>
                        <a
                          className="text-primary mono"
                          href={item.url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          {item.url.replace("https://", "")}
                        </a>
                      </p>
                    )}
                    {item.ports.length > 0 && (
                      <p className="mono">
                        {t("Ports")}: {item.ports.join(" · ")}
                      </p>
                    )}
                  </div>
                  {item.url && <CopyButton value={item.url} />}
                </div>
              ))}
              {!project.url && !project.mailpitUrl && !project.services.length && (
                <p className="text-xs text-muted-foreground py-3">
                  {t("No URLs or services reported.")}
                </p>
              )}
            </div>
          </section>
        </div>
      )}
      {activeTab === "Resources" && (
        <>
          <div className="filters">
            <Select
              value={activeService}
              onChange={setService}
              options={serviceOptions}
              label={t("Container")}
            />
            <span className="text-xs text-muted-foreground mono">
              {`ddev-${name}-${activeService}`}
            </span>
          </div>
          <div className="charts-grid">
            {(["cpu", "ram"] as const).map((kind) => (
              <section className="panel" key={kind}>
                <PanelHeader
                  title={`${activeService} · ${kind === "cpu" ? t("CPU utilization") : t("Memory usage")}`}
                />
                <div className="chart-stat">
                  <strong>
                    {kind === "cpu" ? `${cpuValue.toFixed(1)}%` : `${Math.round(ramValue)} MB`}
                  </strong>
                </div>
                <div className="chart-wrap">
                  <ResourceChart kind={kind} history={history} />
                </div>
              </section>
            ))}
          </div>
          <section className="panel">
            <PanelHeader title={t("Disk usage")} icon={<HardDrive />} />
            <div className="px-5 pb-5">
              <span className="text-xs muted">{t("Project disk usage")}</span>
              <p className="mono text-lg mt-1">{project.diskLabel || `${project.disk} GB`}</p>
              <p className="text-xs text-muted-foreground mt-1">
                {t("Total size reported by the agent.")}
              </p>
            </div>
          </section>
        </>
      )}
      {activeTab === "Logs" && (
        <section className="panel">
          <div className="terminal-toolbar">
            <Terminal size={16} className="text-muted-foreground" />
            <Select
              value={activeService}
              onChange={setService}
              options={serviceOptions}
              label={t("Log service")}
            />
            <div className="search-input">
              <Search />
              <input
                aria-label={t("Search logs")}
                value={logSearch}
                onChange={(e) => setLogSearch(e.target.value)}
                placeholder={t("Search logs…")}
              />
            </div>
            <label className="ml-auto flex items-center gap-2 text-xs">
              <Switch checked={follow} onCheckedChange={setFollow} aria-label={t("Follow logs")} />
              {t("Follow")}
            </label>
            <Button
              variant="outline"
              size="sm"
              disabled={!visibleLogs.length}
              onClick={() => downloadText(`${name}-${activeService}.log`, visibleLogs.join("\n"))}
            >
              <Download />
              {t("Download")}
            </Button>
          </div>
          <div className="terminal" role="log" aria-label={t("Project logs")}>
            {visibleLogs.map((line, i) => (
              <div key={`${i}-${line}`}>
                <span className="log-info">[{activeService}]</span> {line}
              </div>
            ))}
            {!visibleLogs.length &&
              (logLines.length ? t("No log entries match your search.") : t("No log entries yet."))}
          </div>
          <div className="table-bottom">
            <span>{t(`${visibleLogs.length} entries · ${activeService} container`)}</span>
            <span>{follow ? t("Following live output") : t("Output paused")}</span>
          </div>
        </section>
      )}
      {activeTab === "Activity" && (
        <div className="space-y-5">
          <section className="panel">
            <PanelHeader title={t("Project activity")} />
            {audits.length ? (
              <div className="activity-list">
                {audits.map((entry) => (
                  <div className="activity-row" key={`audit-${entry.id}`}>
                    <span className={`activity-icon ${entry.kind}`}>
                      {entry.kind === "success" ? <Check size={12} /> : <RefreshCw size={12} />}
                    </span>
                    <div>
                      <p>
                        <strong>{t(entry.user)}</strong> {t(entry.action)}
                        <br />
                        <span className="mono text-foreground">{t(entry.project)}</span> ·{" "}
                        {t(entry.result)}
                      </p>
                      <small>{t(entry.time)}</small>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <Empty
                title={t("No recent activity")}
                description={t("No audit entries for this project.")}
              />
            )}
          </section>
          <section className="panel">
            <PanelHeader title={t("Recent jobs")} icon={<RefreshCw />} />
            {projectJobs.length ? (
              <div>
                {projectJobs.map((job) => (
                  <div className="job-item" key={job.id}>
                    <div className="job-heading">
                      <span className="flex items-center gap-2">
                        <RefreshCw size={13} className="text-primary" />
                        {t(job.action)}
                      </span>
                      <span className="mono text-muted-foreground text-xs">
                        {t(job.status.charAt(0).toUpperCase() + job.status.slice(1))}
                      </span>
                    </div>
                    <p>{t(job.project)}</p>
                    <div className="job-meta">
                      <span>{t(job.duration)}</span>
                      <span>{t(job.user)}</span>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="px-5 pb-5 text-xs text-muted-foreground">{t("No recent jobs")}</p>
            )}
          </section>
        </div>
      )}
      <Dialog open={metaOpen} onOpenChange={setMetaOpen}>
        <DialogContent>
          <DialogTitle>{t("Edit tags")}</DialogTitle>
          <DialogDescription>{t("Edit the project tags and owner.")}</DialogDescription>
          <form className="space-y-4" onSubmit={(event) => void submitMeta(event)}>
            <Field label={t("Tags (comma separated)")}>
              <input value={tagsValue} onChange={(event) => setTagsValue(event.target.value)} />
            </Field>
            <Field label={t("Owner")}>
              <input
                value={ownerValue}
                maxLength={120}
                onChange={(event) => setOwnerValue(event.target.value)}
              />
            </Field>
            {metaError && <p className="text-xs text-destructive">{metaError}</p>}
            <div className="flex justify-end gap-2 pt-4">
              <Button type="button" variant="outline" onClick={() => setMetaOpen(false)}>
                {t("Cancel")}
              </Button>
              <Button type="submit" disabled={metaSaving}>
                {t("Save")}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
