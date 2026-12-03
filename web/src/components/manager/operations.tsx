import { Fragment, useEffect, useRef, useState } from "react";
import { t } from "@/lib/i18n";
import { ChevronDown, ChevronRight, CircleStop, Download, RefreshCw, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageTitle, Select, StatusBadge, Empty } from "./common";
import { useManager } from "./store";
import { canAdmin, canOperate } from "@/lib/domain";
import { downloadFile } from "@/lib/api";
export function Jobs() {
  const { jobs, role, operate, cancelJob, confirm, liveConnected } = useManager();
  const [filter, setFilter] = useState("All statuses");
  const [search, setSearch] = useState("");
  const [expanded, setExpanded] = useState<string[]>([]);
  const [logs, setLogs] = useState<Record<string, string[]>>({});
  const sources = useRef(new Map<string, EventSource>());
  const visible = jobs.filter(
    (j) =>
      (filter === "All statuses" || j.status === filter.toLowerCase()) &&
      `${j.project} ${j.action}`.toLowerCase().includes(search.toLowerCase()),
  );

  useEffect(() => {
    const open = sources.current;
    for (const [id, source] of open) {
      if (expanded.includes(id)) continue;
      source.close();
      open.delete(id);
    }
    if (typeof EventSource === "undefined") return;
    for (const id of expanded) {
      if (open.has(id)) continue;
      setLogs((current) => ({ ...current, [id]: [] }));
      const source = new EventSource(`/api/jobs/${encodeURIComponent(id)}/logs`, {
        withCredentials: true,
      });
      const handleLog = (event: MessageEvent<string>) => {
        setLogs((current) => ({ ...current, [id]: [...(current[id] ?? []), event.data] }));
      };
      const handleEnd = () => {
        source.close();
        open.delete(id);
      };
      source.addEventListener("log", handleLog as EventListener);
      source.addEventListener("end", handleEnd as EventListener);
      source.onerror = () => {};
      open.set(id, source);
    }
  }, [expanded]);

  useEffect(() => {
    const open = sources.current;
    return () => {
      for (const source of open.values()) source.close();
      open.clear();
    };
  }, []);

  function toggle(id: string) {
    setExpanded((current) =>
      current.includes(id) ? current.filter((item) => item !== id) : [...current, id],
    );
  }

  function cancel(jobId: string) {
    confirm(
      t("Cancel job?"),
      t("The running process will be terminated."),
      () => void cancelJob(jobId),
    );
  }

  return (
    <>
      <PageTitle
        title={t("Jobs")}
        description={t("Track queued operations and their live output.")}
      >
        <span className={`live${liveConnected ? "" : " offline"}`}>
          <i />
          {liveConnected ? t("Live") : t("Offline")}
        </span>
      </PageTitle>
      <div className="filters">
        <div className="search-input">
          <Search />
          <input
            placeholder={t("Search jobs…")}
            aria-label={t("Search jobs")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Select
          label={t("Job status")}
          value={filter}
          onChange={setFilter}
          options={["All statuses", "Running", "Queued", "Completed", "Failed", "Cancelled"]}
        />
        <span className="ml-auto text-xs muted">
          {t(`${jobs.filter((j) => j.status === "running").length} running`)} ·{" "}
          {t(`${jobs.filter((j) => j.status === "queued").length} queued`)}
        </span>
      </div>
      <section className="panel">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th />
                <th>{t("Operation")}</th>
                <th>{t("Project")}</th>
                <th>{t("Status")}</th>
                <th>{t("Progress")}</th>
                <th>{t("Started by")}</th>
                <th>{t("Duration")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {visible.map((j) => (
                <Fragment key={j.id}>
                  <tr>
                    <td>
                      <Button
                        variant="ghost"
                        size="icon"
                        aria-label={`${t("Expand job")} ${t(j.action)} ${j.project}`}
                        onClick={() => toggle(j.id)}
                      >
                        {expanded.includes(j.id) ? <ChevronDown /> : <ChevronRight />}
                      </Button>
                    </td>
                    <td>
                      <strong className="font-medium">{t(j.action)}</strong>
                      <p className="text-subtle mono text-[9px] mt-1">{j.id.slice(0, 16)}</p>
                    </td>
                    <td className="mono">{t(j.project)}</td>
                    <td>
                      <StatusBadge status={j.status} />
                    </td>
                    <td>
                      {j.progress === null ? (
                        <span className="text-subtle mono text-[9px]">—</span>
                      ) : (
                        <div className="w-24">
                          <div className="meter">
                            <div
                              className={`meter-fill ${j.status === "completed" ? "success" : ""}`}
                              style={{ width: `${j.progress}%` }}
                            />
                          </div>
                          <span className="text-subtle mono text-[9px]">{j.progress}%</span>
                        </div>
                      )}
                    </td>
                    <td className="muted">{t(j.user)}</td>
                    <td className="mono muted">{t(j.duration)}</td>
                    <td>
                      <div className="flex items-center gap-1">
                        {canAdmin(role) && (j.status === "queued" || j.status === "running") && (
                          <Button
                            variant="ghost"
                            size="icon"
                            aria-label={t("Cancel job")}
                            onClick={() => cancel(j.id)}
                          >
                            <CircleStop />
                          </Button>
                        )}
                        {j.status === "failed" ? (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={!canOperate(role)}
                            onClick={() => operate(j.project, j.action)}
                          >
                            <RefreshCw />
                            {t("Retry")}
                          </Button>
                        ) : (
                          <Button
                            variant="ghost"
                            size="icon"
                            aria-label={t("Download job logs")}
                            onClick={() => {
                              void downloadFile(
                                `/api/jobs/${encodeURIComponent(j.id)}/logs.txt`,
                                `${j.id}.log`,
                              );
                            }}
                          >
                            <Download />
                          </Button>
                        )}
                      </div>
                    </td>
                  </tr>
                  {expanded.includes(j.id) && (
                    <tr>
                      <td colSpan={8} className="p-0">
                        <div className="inline-job-log">
                          {(logs[j.id] ?? []).map((line, i) => (
                            <div key={i}>{line}</div>
                          ))}
                          {j.status === "running" && (
                            <span className="text-primary animate-pulse">▍</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        {!visible.length && <Empty />}
        <div className="table-bottom">
          <span>{t(`${visible.length} operations`)}</span>
          <span>{t(`${jobs.length} operations recorded`)}</span>
        </div>
      </section>
    </>
  );
}
