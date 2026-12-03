import { useEffect, useState, type ReactNode } from "react";
import { Link, useRouterState, useNavigate } from "@tanstack/react-router";
import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  Code2,
  Command,
  FolderGit2,
  GitBranch,
  Globe,
  LayoutDashboard,
  ListChecks,
  LogOut,
  Menu,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings2,
  Shield,
  ShieldAlert,
  Sun,
  Terminal,
  Users,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuLabel,
} from "@/components/ui/dropdown-menu";
import { Logo, StatusBadge } from "./common";
import { useManager } from "./store";
import { apiFetch } from "@/lib/api";
import type { ApiSystemInfo } from "@/lib/api-types";
import { t } from "@/lib/i18n";
import { initials } from "@/lib/map";
const mainNav = [
  { to: "/", label: "Overview", icon: LayoutDashboard },
  { to: "/projects", label: "Projects", icon: FolderGit2 },
  { to: "/jobs", label: "Jobs", icon: ListChecks },
] as const;
const adminNav = [
  { to: "/admin/users", label: "Users", icon: Users },
  { to: "/admin/roles", label: "Roles & permissions", icon: Shield },
  { to: "/admin/audit", label: "Audit log", icon: Activity },
  { to: "/admin/settings", label: "Settings", icon: Settings2 },
] as const;
export function ManagerShell({ children }: { children: ReactNode }) {
  const path = useRouterState({ select: (s) => s.location.pathname });
  const {
    projects,
    jobs,
    user,
    role,
    theme,
    setTheme,
    language,
    setLanguage,
    logout,
    confirmation,
    clearConfirmation,
    liveConnected,
  } = useManager();
  const [collapsed, setCollapsed] = useState(false);
  const [mobile, setMobile] = useState(false);
  const [command, setCommand] = useState(false);
  const [search, setSearch] = useState("");
  const navigate = useNavigate();
  const showAdmin = role === "Admin";
  const systemQuery = useQuery({
    queryKey: ["system"],
    queryFn: () => apiFetch<ApiSystemInfo>("/api/system/info"),
    enabled: showAdmin,
  });
  const ipFilterDisabled = showAdmin && systemQuery.data?.ip_filter_enabled === false;
  const commandPages = showAdmin ? [...mainNav, ...adminNav] : [...mainNav];
  useEffect(() => {
    const handler = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === "k") {
        e.preventDefault();
        setCommand((c) => !c);
      }
    };
    document.addEventListener("keydown", handler);
    return () => document.removeEventListener("keydown", handler);
  }, []);
  useEffect(() => {
    setMobile(false);
  }, [path]);
  if (path === "/login" || path === "/change-password") return <>{children}</>;
  const title =
    path === "/"
      ? t("Overview")
      : path === "/profile"
        ? t("My profile")
        : path.startsWith("/projects/")
          ? t("Project details")
          : ([...mainNav, ...adminNav].find((n) => n.to === path)?.label ?? t("DDEV Hub"));
  const filteredProjects = projects.filter((p) => p.name.includes(search.toLowerCase()));
  return (
    <div className={`app-shell ${collapsed ? "collapsed" : ""} ${mobile ? "mobile-open" : ""}`}>
      {mobile && <div className="sidebar-scrim" onClick={() => setMobile(false)} />}
      <aside className="sidebar">
        <div className="sidebar-brand">
          <Link to="/" aria-label={t("DDEV Hub overview")}>
            <Logo small={collapsed} />
          </Link>
        </div>
        <nav>
          <div className="nav-group">
            <div className="nav-label">{t("Workspace")}</div>
            {mainNav.map((n) => (
              <Button
                asChild
                variant="ghost"
                className={`nav-link ${path === n.to || (n.to === "/projects" && path.startsWith("/projects/")) ? "active" : ""}`}
                key={n.to}
                title={collapsed ? t(n.label) : undefined}
              >
                <Link to={n.to}>
                  <n.icon />
                  <span>{t(n.label)}</span>
                  {n.to === "/projects" && <span className="nav-count">{projects.length}</span>}
                  {n.to === "/jobs" && (
                    <span className="nav-count">
                      {jobs.filter((j) => j.status === "running").length}
                    </span>
                  )}
                </Link>
              </Button>
            ))}
          </div>
          {showAdmin && (
            <div className="nav-group">
              <div className="nav-label">{t("Administration")}</div>
              {adminNav.map((n) => (
                <Button
                  asChild
                  variant="ghost"
                  className={`nav-link ${path === n.to ? "active" : ""}`}
                  key={n.to}
                  title={collapsed ? t(n.label) : undefined}
                >
                  <Link to={n.to}>
                    <n.icon />
                    <span>{t(n.label)}</span>
                  </Link>
                </Button>
              ))}
            </div>
          )}
        </nav>
        <div className="sidebar-bottom">
          <div className="sidebar-footer">
            <Button
              variant="ghost"
              size="icon"
              aria-label={collapsed ? t("Expand sidebar") : t("Collapse sidebar")}
              title={collapsed ? t("Expand sidebar") : t("Collapse sidebar")}
              onClick={() => {
                if (window.innerWidth < 700) setMobile(false);
                else setCollapsed((c) => !c);
              }}
            >
              {collapsed ? <PanelLeftOpen size={14} /> : <PanelLeftClose size={14} />}
            </Button>
          </div>
        </div>
      </aside>
      <div className="app-content">
        <header className="topbar">
          <div className="breadcrumbs">
            <Button
              variant="ghost"
              size="icon"
              className="mobile-trigger"
              aria-label={t("Open navigation")}
              onClick={() => setMobile(true)}
            >
              <Menu />
            </Button>
            <span>{t("Workspace")}</span>
            <ChevronRight size={12} />
            <span>{t(title)}</span>
          </div>
          <div className="topbar-tools">
            <Button
              variant="ghost"
              className="search-trigger"
              onClick={() => {
                setSearch("");
                setCommand(true);
              }}
              aria-label={t("Search projects and commands")}
            >
              <Search size={14} />
              <span>{t("Search anything…")}</span>
              <kbd>⌘ K</kbd>
            </Button>
            <div className="lang-switch" role="group" aria-label={t("Language")}>
              {(["FR", "EN"] as const).map((l) => (
                <Button
                  key={l}
                  variant="ghost"
                  size="sm"
                  aria-pressed={language === l}
                  className={language === l ? "active" : ""}
                  onClick={() => setLanguage(l)}
                >
                  {l}
                </Button>
              ))}
            </div>
            <span className={`live${liveConnected ? "" : " offline"}`}>
              <i />
              {liveConnected ? t("Live") : t("Offline")}
            </span>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon" aria-label={t("User menu")}>
                  <span className="avatar">{initials(user?.name ?? "")}</span>
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-60">
                <DropdownMenuLabel>
                  <div className="font-medium text-xs">{user?.name || "—"}</div>
                  <div className="font-normal text-[10px] text-muted-foreground mt-1">
                    {user?.email || "—"}
                  </div>
                </DropdownMenuLabel>
                <DropdownMenuItem asChild>
                  <Link to="/profile">
                    <Users />
                    {t("My profile")}
                  </Link>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem onSelect={() => setTheme(theme === "dark" ? "light" : "dark")}>
                  {theme === "dark" ? <Sun /> : <Moon />}
                  {theme === "dark" ? t("Light theme") : t("Dark theme")}
                </DropdownMenuItem>
                <DropdownMenuItem
                  onSelect={() => {
                    setLanguage(language === "EN" ? "FR" : "EN");
                  }}
                >
                  <Globe />
                  {t("Language")}
                  <span className="ml-auto mono text-xs">{language}</span>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  onSelect={() => {
                    void logout().finally(() => navigate({ to: "/login" }));
                  }}
                >
                  <LogOut />
                  {t("Sign out")}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </header>
        <main className="main">
          {ipFilterDisabled && (
            <div className="admin-banner" role="alert">
              <ShieldAlert />
              <span>
                {t("IP filtering is disabled. Restrict access before exposing DDEV Hub publicly.")}
              </span>
              <Link to="/admin/settings">{t("Configure settings")}</Link>
            </div>
          )}
          {children}
        </main>
      </div>
      <Dialog open={command} onOpenChange={setCommand}>
        <DialogContent>
          <DialogTitle>{t("Search workspace")}</DialogTitle>
          <DialogDescription>{t("Projects and destinations")}</DialogDescription>
          <div className="search-input max-w-none">
            <Search />
            <input
              autoFocus
              placeholder={t("Search projects or pages…")}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              aria-label={t("Command search")}
            />
          </div>
          <div className="command-results">
            <span className="nav-label">{t("Pages")}</span>
            {commandPages
              .filter((n) => n.label.toLowerCase().includes(search.toLowerCase()))
              .map((n) => (
                <Button
                  key={n.to}
                  variant="ghost"
                  className="command-result"
                  onClick={() => {
                    setCommand(false);
                    void navigate({ to: n.to });
                  }}
                >
                  <n.icon />
                  {t(n.label)}
                  <ChevronRight className="ml-auto" />
                </Button>
              ))}
            <span className="nav-label">{t("Projects")}</span>
            {filteredProjects.map((p) => (
              <Button
                key={p.name}
                variant="ghost"
                className="command-result"
                onClick={() => {
                  setCommand(false);
                  void navigate({ to: "/projects/$name", params: { name: p.name } });
                }}
              >
                <FolderGit2 />
                <span className="mono">{t(p.name)}</span>
                <StatusBadge status={p.status} />
              </Button>
            ))}
          </div>
        </DialogContent>
      </Dialog>
      <Dialog
        open={!!confirmation}
        onOpenChange={(open) => {
          if (!open) clearConfirmation();
        }}
      >
        <DialogContent>
          <DialogTitle>{t(confirmation?.title ?? "")}</DialogTitle>
          <DialogDescription>{t(confirmation?.description ?? "")}</DialogDescription>
          <div className="flex justify-end gap-2 pt-4">
            <Button variant="outline" onClick={clearConfirmation}>
              {t("Cancel")}
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                confirmation?.action();
                clearConfirmation();
              }}
            >
              {t("Confirm")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
