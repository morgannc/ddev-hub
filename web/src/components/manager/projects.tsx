import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQueryClient } from "@tanstack/react-query";
import { t, toast } from "@/lib/i18n";
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  Check,
  ChevronRight,
  ChevronsUpDown,
  ExternalLink,
  FolderGit2,
  GitBranch,
  LayoutGrid,
  List,
  Play,
  Plus,
  RefreshCw,
  Search,
  Square,
  Tag,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import { useManager } from "./store";
import { PageTitle, Select, StatusBadge, ProjectActions, CopyButton, Empty, Field } from "./common";
import { canAdmin, canOperate, type Project } from "@/lib/domain";
import { apiFetch } from "@/lib/api";

type SortKey =
  | "name"
  | "status"
  | "type"
  | "php"
  | "db"
  | "url"
  | "cpu"
  | "ram"
  | "disk"
  | "branch"
  | "activityAt"
  | "tags";

type Direction = "asc" | "desc";

const compareText = (a: string, b: string) =>
  a.localeCompare(b, undefined, { sensitivity: "base" });

const comparators: Record<SortKey, (a: Project, b: Project) => number> = {
  name: (a, b) => compareText(a.name, b.name),
  status: (a, b) => compareText(a.status, b.status),
  type: (a, b) => compareText(a.type, b.type) || compareText(a.cms, b.cms),
  php: (a, b) => compareText(a.php, b.php),
  db: (a, b) => compareText(a.db, b.db),
  url: (a, b) => compareText(a.url, b.url),
  cpu: (a, b) => a.cpu - b.cpu,
  ram: (a, b) => a.ram - b.ram,
  disk: (a, b) => a.disk - b.disk,
  branch: (a, b) => compareText(a.branch, b.branch),
  activityAt: (a, b) => a.activityAt - b.activityAt,
  tags: (a, b) => compareText(a.tags.join(", "), b.tags.join(", ")),
};

function displayHost(url: string): string {
  if (!url) return "—";
  try {
    return new URL(url).host;
  } catch {
    return url;
  }
}

function SortHeader({
  label,
  sortKey,
  sort,
  onSort,
}: {
  label: string;
  sortKey: SortKey;
  sort: { key: SortKey; direction: Direction } | null;
  onSort: (key: SortKey) => void;
}) {
  const active = sort?.key === sortKey;
  const direction = active ? sort.direction : null;
  return (
    <th
      aria-sort={direction === "asc" ? "ascending" : direction === "desc" ? "descending" : "none"}
    >
      <button
        type="button"
        className={`sort-header${active ? " active" : ""}`}
        onClick={() => onSort(sortKey)}
        title={label}
      >
        {label}
        {direction === "asc" ? (
          <ArrowUp className="inline size-3" />
        ) : direction === "desc" ? (
          <ArrowDown className="inline size-3" />
        ) : (
          <ChevronsUpDown className="inline size-3 opacity-40" />
        )}
      </button>
    </th>
  );
}

export function Projects() {
  const { projects, bulkOperate, confirm, role, addTag } = useManager();
  const queryClient = useQueryClient();
  const [view, setView] = useState("table");
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState("All statuses");
  const [type, setType] = useState("All types");
  const [php, setPhp] = useState("All PHP");
  const [tag, setTag] = useState("All tags");
  const [owner, setOwner] = useState("All owners");
  const [sort, setSort] = useState("Name");
  const [sortedBy, setSortedBy] = useState<{ key: SortKey; direction: Direction } | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [tagOpen, setTagOpen] = useState(false);
  const [tagValue, setTagValue] = useState("");
  const [tagError, setTagError] = useState<string | null>(null);
  const [rescanning, setRescanning] = useState(false);
  const ownerOptions = ["All owners", ...new Set(projects.map((p) => p.owner))];
  const typeOptions = ["All types", ...new Set(projects.map((p) => p.type).filter(Boolean))].sort(
    (a, b) => a.localeCompare(b),
  );
  const phpOptions = ["All PHP", ...new Set(projects.map((p) => p.php).filter(Boolean))].sort(
    (a, b) => a.localeCompare(b),
  );
  const tagOptions = ["All tags", ...new Set(projects.flatMap((p) => p.tags))].sort((a, b) =>
    a.localeCompare(b),
  );
  const query = search.trim().toLowerCase();
  const filtered = projects
    .filter(
      (p) =>
        (!query || p.name.toLowerCase().includes(query) || p.path.toLowerCase().includes(query)) &&
        (status === "All statuses" || p.status === status.toLowerCase()) &&
        (type === "All types" || p.type === type) &&
        (php === "All PHP" || p.php === php) &&
        (tag === "All tags" || p.tags.includes(tag)) &&
        (owner === "All owners" || p.owner === owner),
    )
    .sort((a, b) => {
      if (sortedBy) {
        const result = comparators[sortedBy.key](a, b) || compareText(a.name, b.name);
        return sortedBy.direction === "asc" ? result : -result;
      }
      return sort === "Memory"
        ? b.ram - a.ram
        : sort === "CPU"
          ? b.cpu - a.cpu
          : sort === "Activity"
            ? b.activityAt - a.activityAt
            : a.name.localeCompare(b.name);
    });
  function toggleSort(key: SortKey) {
    setSortedBy((current) =>
      current?.key === key
        ? { key, direction: current.direction === "asc" ? "desc" : "asc" }
        : { key, direction: "asc" },
    );
  }
  const allowed = canOperate(role);
  const selectAll = () =>
    setSelected(selected.length === filtered.length ? [] : filtered.map((p) => p.name));
  const toggle = (name: string) =>
    setSelected((s) => (s.includes(name) ? s.filter((n) => n !== name) : [...s, name]));
  function bulk(action: string) {
    const run = async () => {
      await bulkOperate(selected, action);
      setSelected([]);
    };
    if (action === "Stop")
      confirm(
        `Stop ${t(`${selected.length} selected`)} projects?`,
        "All selected project containers will be stopped.",
        run,
      );
    else run();
  }

  async function rescan() {
    setRescanning(true);
    try {
      await apiFetch<{ status: string }>("/api/discovery/rescan", { method: "POST" });
      toast.success("Rescan started");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error("Unable to rescan projects");
    } finally {
      setRescanning(false);
    }
  }

  function openTagDialog() {
    setTagValue("");
    setTagError(null);
    setTagOpen(true);
  }

  async function submitTag(event: React.FormEvent) {
    event.preventDefault();
    const value = tagValue.trim();
    if (!value || value.length > 32) {
      setTagError(t("Tag must be 1 to 32 characters."));
      return;
    }
    const exceedsLimit = selected.some((name) => {
      const project = projects.find((item) => item.name === name);
      return new Set([...(project?.tags ?? []), value]).size > 20;
    });
    if (exceedsLimit) {
      setTagError(t("A project can have at most 20 tags."));
      return;
    }
    setTagError(null);
    const updated = await addTag(selected, value);
    if (updated) {
      setTagOpen(false);
      setTagValue("");
      setSelected([]);
    }
  }

  return (
    <>
      <PageTitle
        title={t("Projects")}
        description={t("Monitor and manage all your DDEV projects.")}
      >
        <Button
          variant="outline"
          size="sm"
          disabled={!canAdmin(role) || rescanning}
          onClick={() => void rescan()}
        >
          <RefreshCw />
          {t("Rescan projects")}
        </Button>
      </PageTitle>
      <div className="filters">
        <div className="search-input">
          <Search />
          <input
            aria-label={t("Search projects")}
            placeholder={t("Search projects…")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Select
          label={t("Status filter")}
          value={status}
          onChange={setStatus}
          options={[
            "All statuses",
            "Running",
            "Stopped",
            "Degraded",
            "Missing",
            "Starting",
            "Stopping",
            "Error",
          ]}
        />
        <Select label={t("Type filter")} value={type} onChange={setType} options={typeOptions} />
        <Select label={t("PHP filter")} value={php} onChange={setPhp} options={phpOptions} />
        <Select label={t("Tag filter")} value={tag} onChange={setTag} options={tagOptions} />
        <Select
          label={t("Owner filter")}
          value={owner}
          onChange={setOwner}
          options={ownerOptions}
        />
        <div className="ml-auto flex gap-2">
          <Select
            label={t("Sort projects")}
            value={sort}
            onChange={setSort}
            options={["Name", "CPU", "Memory", "Activity"]}
          />
          <div className="periods">
            <Button
              variant="ghost"
              className={view === "table" ? "active" : ""}
              size="icon"
              aria-label={t("Table view")}
              onClick={() => setView("table")}
            >
              <List />
            </Button>
            <Button
              variant="ghost"
              className={view === "grid" ? "active" : ""}
              size="icon"
              aria-label={t("Grid view")}
              onClick={() => setView("grid")}
            >
              <LayoutGrid />
            </Button>
          </div>
        </div>
      </div>
      {selected.length > 0 && (
        <div className="banner">
          <strong>{t(`${selected.length} selected`)}</strong>
          <Button variant="ghost" size="sm" disabled={!allowed} onClick={() => bulk("Start")}>
            <Play />
            {t("Start")}
          </Button>
          <Button variant="ghost" size="sm" disabled={!allowed} onClick={() => bulk("Stop")}>
            <Square />
            {t("Stop")}
          </Button>
          <Button variant="ghost" size="sm" disabled={!allowed} onClick={() => bulk("Restart")}>
            <RefreshCw />
            {t("Restart")}
          </Button>
          <Button variant="ghost" size="sm" disabled={!canAdmin(role)} onClick={openTagDialog}>
            <Tag />
            {t("Add tag")}
          </Button>
        </div>
      )}
      {view === "table" ? (
        <section className="panel">
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>
                    <input
                      type="checkbox"
                      aria-label={t("Select all projects")}
                      checked={!!filtered.length && selected.length === filtered.length}
                      onChange={selectAll}
                    />
                  </th>
                  <SortHeader
                    label={t("Project")}
                    sortKey="name"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Status")}
                    sortKey="status"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Type / CMS")}
                    sortKey="type"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader label={t("PHP")} sortKey="php" sort={sortedBy} onSort={toggleSort} />
                  <SortHeader
                    label={t("Database")}
                    sortKey="db"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader label={t("URL")} sortKey="url" sort={sortedBy} onSort={toggleSort} />
                  <SortHeader label={t("CPU")} sortKey="cpu" sort={sortedBy} onSort={toggleSort} />
                  <SortHeader
                    label={t("Memory")}
                    sortKey="ram"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Disk")}
                    sortKey="disk"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Branch")}
                    sortKey="branch"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Last activity")}
                    sortKey="activityAt"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <SortHeader
                    label={t("Tags")}
                    sortKey="tags"
                    sort={sortedBy}
                    onSort={toggleSort}
                  />
                  <th>{t("Actions")}</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((p) => (
                  <tr key={p.name}>
                    <td>
                      <input
                        type="checkbox"
                        aria-label={`${t("Select project")} ${p.name}`}
                        checked={selected.includes(p.name)}
                        onChange={() => toggle(p.name)}
                      />
                    </td>
                    <td>
                      <div className="project-cell">
                        <span className="project-icon">
                          <FolderGit2 size={14} />
                        </span>
                        <div>
                          <Link to="/projects/$name" params={{ name: p.name }}>
                            {t(p.name)}
                          </Link>
                          <p className="mono">{t(p.path)}</p>
                          {p.outsideRoot && <span className="tag">{t("Outside root")}</span>}
                        </div>
                      </div>
                    </td>
                    <td>
                      <StatusBadge status={p.status} />
                    </td>
                    <td>
                      <span className="type-badge">
                        <b>{t(p.type)}</b>
                        <br />
                        {t(p.cms)}
                      </span>
                    </td>
                    <td className="mono">{t(p.php)}</td>
                    <td className="mono text-muted-foreground">{t(p.db)}</td>
                    <td>
                      {p.url ? (
                        <div className="flex items-center gap-1">
                          <a
                            href={p.url}
                            target="_blank"
                            rel="noreferrer"
                            className="text-primary mono"
                          >
                            {displayHost(p.url)}
                          </a>
                          <CopyButton value={p.url} />
                        </div>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </td>
                    <td className="mono">{p.cpu}%</td>
                    <td className="mono">{p.ram} MB</td>
                    <td className="mono">{p.disk} GB</td>
                    <td>
                      <span className="flex items-center gap-1.5 text-muted-foreground">
                        <GitBranch size={12} />
                        {t(p.branch)}
                      </span>
                    </td>
                    <td className="text-muted-foreground">{t(p.activity)}</td>
                    <td>
                      {p.tags.map((tk) => (
                        <span className="tag" key={tk}>
                          {t(tk)}
                        </span>
                      ))}
                    </td>
                    <td>
                      <ProjectActions project={p} compact disabled={p.outsideRoot} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!filtered.length && <Empty />}
          <div className="table-bottom">
            <span>
              {filtered.length} {t("of")} {projects.length} {t("projects")}
            </span>
            <span className="flex items-center gap-2">
              <span className="dot" />
              {t("Auto-detection enabled")}
            </span>
          </div>
        </section>
      ) : (
        <>
          <div className="project-grid">
            {filtered.map((p) => (
              <section className="panel project-card" key={p.name}>
                <div className="project-card-top">
                  <span className="project-icon">
                    <FolderGit2 size={16} />
                  </span>
                  <div>
                    <Link to="/projects/$name" params={{ name: p.name }}>
                      <h3>{t(p.name)}</h3>
                    </Link>
                    <span className="type-badge">
                      {p.type} {p.cms}
                    </span>
                    {p.outsideRoot && <span className="tag">{t("Outside root")}</span>}
                  </div>
                  <div className="ml-auto">
                    <StatusBadge status={p.status} />
                  </div>
                </div>
                <div className="flex justify-between mono text-xs">
                  <span>{p.cpu}% CPU</span>
                  <span>{p.ram} MB RAM</span>
                  <span>{p.disk} GB</span>
                </div>
                <p className="project-path mono">{t(p.path)}</p>
                <div className="project-card-bottom">
                  <span className="tag">{p.tags[0]}</span>
                  <ProjectActions project={p} compact disabled={p.outsideRoot} />
                </div>
              </section>
            ))}
          </div>
          {!filtered.length && <Empty />}
        </>
      )}
      <Dialog open={tagOpen} onOpenChange={setTagOpen}>
        <DialogContent>
          <DialogTitle>{t("Add tag")}</DialogTitle>
          <DialogDescription>{t("Add a tag to every selected project.")}</DialogDescription>
          <form className="space-y-4" onSubmit={(event) => void submitTag(event)}>
            <Field label={t("Tag")}>
              <input
                autoFocus
                value={tagValue}
                onChange={(event) => setTagValue(event.target.value)}
              />
            </Field>
            {tagError && <p className="text-xs text-destructive">{tagError}</p>}
            <div className="flex justify-end gap-2 pt-4">
              <Button type="button" variant="outline" onClick={() => setTagOpen(false)}>
                {t("Cancel")}
              </Button>
              <Button type="submit" disabled={!tagValue.trim() || !selected.length}>
                {t("Save")}
              </Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
