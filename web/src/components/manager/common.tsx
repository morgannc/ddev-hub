import { type ReactNode } from "react";
import {
  Check,
  ChevronDown,
  ExternalLink,
  MoreHorizontal,
  Play,
  RotateCw,
  Square,
  Copy,
  Terminal,
  Server,
  Shield,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import { Link } from "@tanstack/react-router";
import { t, toast } from "@/lib/i18n";
import { useManager } from "./store";
import { canOperate, type Status, type Project } from "@/lib/domain";
export function Logo({ small = false }: { small?: boolean }) {
  return (
    <span className="brand">
      <svg viewBox="0 0 36 36" aria-label={t("DDEV logo")} className="brand-mark">
        <path d="M7 8h11l9 10-9 10H7V8Z" fill="currentColor" />
        <path
          d="m13 13 6 5-6 5m8-10 5 5-5 5"
          fill="none"
          stroke="var(--background)"
          strokeWidth="2.5"
          strokeLinejoin="round"
        />
      </svg>
      {!small && (
        <span>
          {t("DDEV")}
          <span className="font-normal text-muted-foreground"> {t("Hub")}</span>
        </span>
      )}
    </span>
  );
}
export function IconButton({
  label,
  children,
  onClick,
  disabled = false,
}: {
  label: string;
  children: ReactNode;
  onClick?: () => void;
  disabled?: boolean;
}) {
  return (
    <Button
      variant="ghost"
      size="icon"
      aria-label={label}
      title={label}
      onClick={onClick}
      disabled={disabled}
    >
      {children}
    </Button>
  );
}
export function StatusBadge({ status }: { status: Status | string }) {
  return (
    <span className={`status status-${status}`}>
      <i />
      {t(status.charAt(0).toUpperCase() + status.slice(1))}
    </span>
  );
}
export function PageTitle({
  title,
  description,
  children,
  eyebrow,
}: {
  title: string;
  description: string;
  children?: ReactNode;
  eyebrow?: string;
}) {
  return (
    <div className="page-title">
      <div>
        {eyebrow && <div className="eyebrow">{t(eyebrow)}</div>}
        <h1>{t(title)}</h1>
        <p>{t(description)}</p>
      </div>
      <div className="page-actions">{children}</div>
    </div>
  );
}
export function Forbidden() {
  const { role } = useManager();
  return (
    <div className="py-20 text-center">
      <Shield className="mx-auto size-10 text-muted-foreground mb-5" />
      <p className="mono text-primary text-xs mb-3">{t("403 · FORBIDDEN")}</p>
      <h1 className="text-2xl font-semibold">{t("Administrator privileges required")}</h1>
      <p className="text-muted-foreground mt-3 mb-6">
        {t(`Your ${role} role cannot view this page.`)}
      </p>
      <Button asChild variant="outline">
        <Link to="/">{t("Back to overview")}</Link>
      </Button>
    </div>
  );
}
export function PanelHeader({
  title,
  children,
  icon,
}: {
  title: string;
  children?: ReactNode;
  icon?: ReactNode;
}) {
  return (
    <div className="panel-header">
      <h2>
        {icon}
        {t(title)}
      </h2>
      <div>{children}</div>
    </div>
  );
}
export function Empty({
  title = "No results found",
  description = "Try adjusting your search or filters.",
}: {
  title?: string;
  description?: string;
}) {
  return (
    <div className="empty-state">
      <Server size={30} />
      <h3>{t(title)}</h3>
      <p>{t(description)}</p>
    </div>
  );
}
export function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="field">
      <span>{t(label)}</span>
      {children}
    </label>
  );
}
export function Select({
  value,
  onChange,
  options,
  label,
}: {
  value: string;
  onChange: (v: string) => void;
  options: string[];
  label: string;
}) {
  return (
    <div className="select-wrap">
      <select aria-label={t(label)} value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o} value={o}>
            {t(o)}
          </option>
        ))}
      </select>
      <ChevronDown size={13} />
    </div>
  );
}
export function ProjectActions({
  project,
  compact = false,
  disabled = false,
}: {
  project: Project;
  compact?: boolean;
  disabled?: boolean;
}) {
  const { operate, role, confirm } = useManager();
  const allowed = canOperate(role);
  const busy = project.status === "starting" || project.status === "stopping";
  const blocked = disabled || !allowed || busy;
  function toggle() {
    if (project.status === "running")
      confirm(
        `Stop ${project.name}?`,
        "All project containers will be stopped. Your files and database will be preserved.",
        () => operate(project.name, "Stop"),
      );
    else operate(project.name, "Start");
  }
  return (
    <div className="flex items-center gap-1">
      <Button
        variant={compact ? "ghost" : "outline"}
        size={compact ? "icon" : "sm"}
        title={project.status === "running" ? t("Stop project") : t("Start project")}
        aria-label={`${project.status === "running" ? t("Stop") : t("Start")} ${project.name}`}
        disabled={blocked}
        onClick={toggle}
      >
        {project.status === "running" ? <Square /> : <Play />}
        {!compact && (project.status === "running" ? t("Stop") : t("Start"))}
      </Button>
      {!compact && (
        <Button
          variant="outline"
          size="sm"
          disabled={blocked}
          onClick={() => operate(project.name, "Restart")}
        >
          <RotateCw />
          {t("Restart")}
        </Button>
      )}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={`${t("Actions for")} ${project.name}`}>
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuItem
            onSelect={() => window.open(project.url, "_blank", "noopener,noreferrer")}
          >
            <ExternalLink />
            {t("Open site")}
          </DropdownMenuItem>
          <DropdownMenuItem
            onSelect={() =>
              window.open(`https://${project.name}.ddev.site:8026`, "_blank", "noopener,noreferrer")
            }
          >
            {t("Open Mailpit")}
          </DropdownMenuItem>
          <DropdownMenuItem disabled={blocked} onSelect={() => operate(project.name, "Restart")}>
            <RotateCw />
            {t("Restart")}
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuItem asChild>
            <Link to="/projects/$name" params={{ name: project.name }} search={{ tab: "Logs" }}>
              <Terminal />
              {t("View logs")}
            </Link>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );
}
export function CopyButton({ value }: { value: string }) {
  return (
    <IconButton
      label={t("Copy URL")}
      onClick={() => {
        navigator.clipboard
          .writeText(value)
          .then(() => toast.success("URL copied"))
          .catch(() => toast.error("Could not copy URL"));
      }}
    >
      <Copy size={13} />
    </IconButton>
  );
}
export function CheckValue({ value }: { value: boolean }) {
  return value ? (
    <Check size={17} className="text-success" />
  ) : (
    <span className="text-muted-foreground">—</span>
  );
}
