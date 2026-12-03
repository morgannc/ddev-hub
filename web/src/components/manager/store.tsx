import {
  Fragment,
  createContext,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { setCurrentLanguage, t, toast, type Language } from "@/lib/i18n";
import { useLiveEvents } from "@/lib/use-live-events";
import { type Project, type Role as UiRole, type Job, type Activity } from "@/lib/domain";
import { apiFetch, type MeResponse, type UserPublic } from "@/lib/api";
import type {
  ApiBulkResponse,
  ApiDashboard,
  ApiHostPoint,
  HostMetricsResponse,
  JobsResponse,
  ProjectsResponse,
} from "@/lib/api-types";
import { mapAuditEntry, mapHostHistory, mapJob, mapProject } from "@/lib/map";

type HistoryPoint = { time: string; cpu: number; ram: number };

export type Theme = "light" | "dark";

type Store = {
  projects: Project[];
  jobs: Job[];
  activity: Activity[];
  history: HistoryPoint[];
  dashboard: ApiDashboard | null;
  hostMetrics: ApiHostPoint[];
  user: UserPublic | null;
  role: UiRole;
  permissions: string[];
  mustChangePassword: boolean;
  hasAdmin: boolean;
  authLoading: boolean;
  liveConnected: boolean;
  login: (email: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  refreshMe: () => Promise<void>;
  theme: Theme;
  setTheme: (t: Theme) => void;
  language: Language;
  setLanguage: (l: Language) => void;
  operate: (name: string, action: string) => Promise<void>;
  cancelJob: (id: string) => Promise<void>;
  bulkOperate: (names: string[], action: string) => Promise<void>;
  addTag: (names: string[], tag: string) => Promise<boolean>;
  confirm: (title: string, description: string, action: () => void) => void;
  confirmation: { title: string; description: string; action: () => void } | null;
  clearConfirmation: () => void;
};

const Context = createContext<Store | null>(null);

function normalizeLanguage(value: string | undefined): Language | null {
  const language = value?.toLowerCase();
  return language === "en" ? "EN" : language === "fr" ? "FR" : null;
}

function storedLanguage(): Language | null {
  try {
    return normalizeLanguage(window.localStorage.getItem("ddev-language") ?? undefined);
  } catch {
    return null;
  }
}

function storedTheme(): Theme | null {
  try {
    const theme = window.localStorage.getItem("ddev-theme");
    return theme === "light" || theme === "dark" ? theme : null;
  } catch {
    return null;
  }
}

function browserLanguage(): Language | null {
  try {
    const language = navigator.language?.toLowerCase() ?? "";
    if (language.startsWith("fr")) return "FR";
    if (language.startsWith("en")) return "EN";
    return null;
  } catch {
    return null;
  }
}

export function ManagerProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const meQuery = useQuery({
    queryKey: ["me"],
    queryFn: () => apiFetch<MeResponse>("/api/auth/me"),
    retry: false,
    staleTime: 15_000,
  });

  const [signedOut, setSignedOut] = useState(false);

  const me = meQuery.data;
  const user = signedOut ? null : (me?.user ?? null);
  const role: UiRole = !signedOut && me?.role === "admin" ? "Admin" : "Viewer";
  const permissions = signedOut ? [] : (me?.permissions ?? []);
  const mustChangePassword = signedOut
    ? false
    : (me?.must_change_password ?? me?.user?.must_change_password ?? false);
  const hasAdmin = me?.has_admin ?? false;
  const authLoading = meQuery.isPending;

  const connected = Boolean(user);
  const projectsQuery = useQuery({
    queryKey: ["projects"],
    queryFn: () => apiFetch<ProjectsResponse>("/api/projects"),
    enabled: connected,
    refetchInterval: 30_000,
  });
  const jobsQuery = useQuery({
    queryKey: ["jobs"],
    queryFn: () => apiFetch<JobsResponse>("/api/jobs"),
    enabled: connected,
    refetchInterval: 15_000,
  });
  const dashboardQuery = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => apiFetch<ApiDashboard>("/api/dashboard"),
    enabled: connected,
    refetchInterval: 30_000,
  });
  const metricsQuery = useQuery({
    queryKey: ["metrics", "host"],
    queryFn: () => apiFetch<HostMetricsResponse>("/api/metrics/host?range=15m"),
    enabled: connected,
    refetchInterval: 15_000,
  });

  const liveConnected = useLiveEvents(queryClient, Boolean(user), (key, params) => {
    const project = params["project"];
    const suffix = typeof project === "string" && project ? ` · ${project}` : "";
    if (key === "job.success") toast.success(t("Job completed") + suffix);
    else if (key === "job.failed") toast.error(t("Job failed") + suffix);
    else if (key === "job.cancelled") toast.info(t("Job cancelled") + suffix);
  });

  const projects = projectsQuery.isError
    ? []
    : (projectsQuery.data?.projects ?? []).map(mapProject);
  const jobs = jobsQuery.isError ? [] : (jobsQuery.data?.jobs ?? []).map(mapJob);
  const activity = dashboardQuery.isError
    ? []
    : (dashboardQuery.data?.recent_activity ?? []).map(mapAuditEntry);
  const history = metricsQuery.isError ? [] : mapHostHistory(metricsQuery.data?.points ?? []);
  const dashboard = dashboardQuery.isError ? null : (dashboardQuery.data ?? null);
  const hostMetrics = metricsQuery.isError ? [] : (metricsQuery.data?.points ?? []);

  const [theme, setThemeState] = useState<Theme>(() => storedTheme() ?? "dark");
  const [language, setLanguageState] = useState<Language>(
    () => storedLanguage() ?? browserLanguage() ?? "EN",
  );
  const languageTouched = useRef(false);

  function setTheme(next: Theme) {
    setThemeState(next);
    try {
      window.localStorage.setItem("ddev-theme", next);
    } catch {
      // Storage unavailable (private mode, quota): the theme stays in memory only.
    }
  }

  useEffect(() => {
    setCurrentLanguage(language);
    document.documentElement.lang = language.toLowerCase();
  }, [language]);

  function setLanguage(l: Language) {
    if (l === language) return;
    languageTouched.current = true;
    setCurrentLanguage(l);
    document.documentElement.lang = l.toLowerCase();
    window.localStorage.setItem("ddev-language", l);
    setLanguageState(l);
    if (user) {
      void apiFetch("/api/profile", {
        method: "PUT",
        json: { name: user.name, language: l.toLowerCase() },
      }).catch(() => {});
    }
  }

  const accountLanguage = normalizeLanguage(user?.language);
  const defaultLanguage = normalizeLanguage(me?.default_language);
  useEffect(() => {
    if (languageTouched.current) return;
    const target =
      accountLanguage ?? storedLanguage() ?? browserLanguage() ?? defaultLanguage ?? "EN";
    if (target === language) return;
    setCurrentLanguage(target);
    document.documentElement.lang = target.toLowerCase();
    setLanguageState(target);
  }, [accountLanguage, defaultLanguage, language]);

  async function login(email: string, password: string) {
    await apiFetch<MeResponse>("/api/auth/login", {
      method: "POST",
      json: { email, password },
    });
    setSignedOut(false);
    await queryClient.invalidateQueries({ queryKey: ["me"] });
  }

  async function logout() {
    languageTouched.current = false;
    setSignedOut(true);
    try {
      await apiFetch<void>("/api/auth/logout", { method: "POST" });
    } catch {
      setSignedOut(true);
    } finally {
      queryClient.removeQueries();
    }
  }

  async function refreshMe() {
    await queryClient.invalidateQueries({ queryKey: ["me"] });
  }

  async function operate(name: string, action: string) {
    try {
      await apiFetch(`/api/projects/${encodeURIComponent(name)}/actions`, {
        method: "POST",
        json: { action: action.toLowerCase() },
      });
      toast.success("Action queued");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error("Action failed");
    }
  }

  async function cancelJob(id: string) {
    try {
      await apiFetch(`/api/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" });
      toast.success(t("Job cancelled"));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
        queryClient.invalidateQueries({ queryKey: ["job"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error(t("Unable to cancel job"));
    }
  }

  async function bulkOperate(names: string[], action: string) {
    try {
      const response = await apiFetch<ApiBulkResponse>("/api/projects/bulk", {
        method: "POST",
        json: { action: action.toLowerCase(), projects: names },
      });
      toast.success(t("Actions queued"));
      const errors = response?.errors ?? [];
      if (errors.length) {
        const detail = errors.map((error) => `${error.project} (${error.code})`).join(", ");
        toast.error(t("Some actions failed"), { description: detail });
      }
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["jobs"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error(t("Action failed"));
    }
  }

  async function addTag(names: string[], rawTag: string): Promise<boolean> {
    const tag = rawTag.trim();
    if (!tag || tag.length > 32) {
      toast.error("Tag must be 1 to 32 characters.");
      return false;
    }
    const targets = names.map((name) => {
      const project = projects.find((item) => item.name === name);
      const tags = [...new Set([...(project?.tags ?? []), tag])];
      return { name, tags, owner: project?.owner ?? "" };
    });
    if (targets.some((target) => target.tags.length > 20)) {
      toast.error("A project can have at most 20 tags.");
      return false;
    }
    try {
      await Promise.all(
        targets.map(({ name, tags, owner }) =>
          apiFetch(`/api/projects/${encodeURIComponent(name)}/meta`, {
            method: "PUT",
            json: { tags, owner },
          }),
        ),
      );
      toast.success("Metadata updated");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["project"] }),
      ]);
      return true;
    } catch {
      toast.error("Unable to update metadata");
      return false;
    }
  }

  const [confirmation, setConfirmation] = useState<Store["confirmation"]>(null);
  useEffect(() => {
    document.documentElement.classList.toggle("light", theme === "light");
    document.documentElement.classList.toggle("dark", theme === "dark");
  }, [theme]);

  return (
    <Context.Provider
      value={{
        projects,
        jobs,
        activity,
        history,
        dashboard,
        hostMetrics,
        user,
        role,
        permissions,
        mustChangePassword,
        hasAdmin,
        authLoading,
        liveConnected,
        login,
        logout,
        refreshMe,
        theme,
        setTheme,
        language,
        setLanguage,
        operate,
        cancelJob,
        bulkOperate,
        addTag,
        confirm: (title, description, action) => setConfirmation({ title, description, action }),
        confirmation,
        clearConfirmation: () => setConfirmation(null),
      }}
    >
      <Fragment key={language}>{children}</Fragment>
    </Context.Provider>
  );
}

export function useManager() {
  const value = useContext(Context);
  if (!value) throw new Error("ManagerProvider is required");
  return value;
}
