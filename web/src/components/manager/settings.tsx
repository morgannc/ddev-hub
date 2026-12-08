import { useEffect, useRef, useState, type FormEvent } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { t, toast } from "@/lib/i18n";
import { KeyRound, Plus, RefreshCw, Save, ShieldAlert, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageTitle, Field, Select } from "./common";
import { AdminGuard } from "./admin";
import { useManager } from "./store";
import { canAdmin } from "@/lib/domain";
import { initials } from "@/lib/map";
import { ApiError, apiFetch, type ProfileResponse } from "@/lib/api";
import type { ApiSettings, ApiSystemInfo } from "@/lib/api-types";

function passwordErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "web.invalid_credentials") return t("Current password is incorrect.");
    if (error.code === "web.network_error") return t("Unable to reach the server.");
    if (error.code === "web.validation_error" && error.params["field"] === "current_password") {
      return t("Current password is incorrect.");
    }
  }
  return t("Password change failed.");
}

function formatBytes(value: number | null): string {
  if (value === null) return "—";
  return new Intl.NumberFormat(undefined, {
    style: "unit",
    unit: "gigabyte",
    unitDisplay: "short",
    maximumFractionDigits: 1,
  }).format(value / 1e9);
}

function formatCount(value: number | null): string {
  return value === null ? "—" : new Intl.NumberFormat().format(value);
}

export function Setting({
  title,
  description,
  children,
}: {
  title: string;
  description: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="setting-row">
      <div>
        <strong>{t(title)}</strong>
        <p>{t(description)}</p>
      </div>
      {children}
    </div>
  );
}
export function Settings() {
  const { role } = useManager();
  const admin = canAdmin(role);
  const queryClient = useQueryClient();
  const [tab, setTab] = useState("Detection");
  const [excluded, setExcluded] = useState<string[]>([]);
  const [exclude, setExclude] = useState("");
  const [saving, setSaving] = useState(false);
  const [rescanning, setRescanning] = useState(false);
  const initialized = useRef(false);

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: () => apiFetch<ApiSettings>("/api/settings"),
    enabled: admin,
  });
  const systemQuery = useQuery({
    queryKey: ["system"],
    queryFn: () => apiFetch<ApiSystemInfo>("/api/system/info"),
    enabled: admin,
  });

  useEffect(() => {
    if (initialized.current || !settingsQuery.data) return;
    initialized.current = true;
    setExcluded(settingsQuery.data.excluded_projects);
  }, [settingsQuery.data]);

  const system = systemQuery.data;
  const duplicate = exclude.trim() !== "" && excluded.includes(exclude.trim());

  function addExclusion() {
    const name = exclude.trim();
    if (!name || excluded.includes(name)) return;
    setExcluded((current) => [...current, name]);
    setExclude("");
  }

  async function saveSettings() {
    const names = Array.from(new Set(excluded.map((name) => name.trim()).filter(Boolean)));
    setExcluded(names);
    setSaving(true);
    try {
      const saved = await apiFetch<ApiSettings>("/api/settings", {
        method: "PUT",
        json: { excluded_projects: names },
      });
      setExcluded(saved.excluded_projects);
      toast.success(t("Settings saved"));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["settings"] }),
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error(t("Unable to save settings"));
    } finally {
      setSaving(false);
    }
  }

  async function rescan() {
    setRescanning(true);
    try {
      await apiFetch<{ status: string }>("/api/discovery/rescan", { method: "POST" });
      toast.success(t("Rescan started"));
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["projects"] }),
        queryClient.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    } catch {
      toast.error(t("Unable to rescan projects"));
    } finally {
      setRescanning(false);
    }
  }

  return (
    <AdminGuard>
      <PageTitle
        title={t("Settings")}
        description={t("Configure project detection and view system information.")}
      >
        <Button
          size="sm"
          onClick={() => void saveSettings()}
          disabled={
            saving || settingsQuery.isPending || (settingsQuery.isError && !settingsQuery.data)
          }
        >
          <Save />
          {t("Save changes")}
        </Button>
      </PageTitle>
      <div className="tabs-bar">
        {["Detection", "System"].map((tk) => (
          <Button
            key={tk}
            variant="ghost"
            className={`tab-button ${tab === tk ? "active" : ""}`}
            onClick={() => setTab(tk)}
          >
            {t(tk)}
          </Button>
        ))}
      </div>
      {tab === "Detection" && (
        <div className="form-section">
          <h2>{t("Automatic project detection")}</h2>
          <p>{t("Discover projects from the DDEV registry and Docker container labels.")}</p>
          {settingsQuery.isPending ? (
            <p className="text-xs muted">{t("Loading…")}</p>
          ) : settingsQuery.isError && !settingsQuery.data ? (
            <p className="text-xs text-destructive">{t("Unable to load settings.")}</p>
          ) : (
            <>
              <Setting title={t("Last scan")} description="—">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={rescanning}
                  onClick={() => void rescan()}
                >
                  <RefreshCw />
                  {t("Rescan now")}
                </Button>
              </Setting>
              <div className="mt-7">
                <Field label={t("Excluded projects")}>
                  <div className="flex gap-2">
                    <input
                      placeholder={t("Project name")}
                      value={exclude}
                      onChange={(e) => setExclude(e.target.value)}
                    />
                    <Button
                      variant="outline"
                      disabled={!exclude.trim() || duplicate}
                      onClick={addExclusion}
                    >
                      <Plus />
                      {t("Add")}
                    </Button>
                  </div>
                </Field>
                <div className="mt-4">
                  {excluded.map((n) => (
                    <Setting key={n} title={n} description={t("Excluded from automatic detection")}>
                      <Button
                        size="icon"
                        variant="ghost"
                        aria-label={`${t("Remove exclusion")} ${n}`}
                        onClick={() => setExcluded((e) => e.filter((x) => x !== n))}
                      >
                        <Trash2 />
                      </Button>
                    </Setting>
                  ))}
                </div>
              </div>
            </>
          )}
        </div>
      )}
      {tab === "System" && (
        <div className="form-section">
          <h2>{t("System information")}</h2>
          <p>{t("Installed services and system diagnostics.")}</p>
          {systemQuery.isPending ? (
            <p className="text-xs muted">{t("Loading…")}</p>
          ) : !system ? (
            <p className="text-xs text-destructive">{t("Unable to load system information.")}</p>
          ) : (
            <>
              {system.exposure_warning && (
                <div className="admin-banner" role="alert" data-testid="exposure-warning">
                  <ShieldAlert />
                  <span>
                    {t(
                      "This hub is reachable from a public URL with no IP filtering. Use a VPN and set HUB_ALLOWED_IPS to your VPN or office ranges before exposing it.",
                    )}
                  </span>
                </div>
              )}
              <Setting title={t("DDEV Hub")} description={system.hub_version} />
              <Setting title={t("Agent")} description={system.agent} />
              <Setting title={t("DDEV version")} description={system.ddev_version ?? "—"} />
              <Setting title={t("Docker version")} description={system.docker_version ?? "—"} />
              <Setting title={t("Installation")} description={system.os ?? "—"} />
              <Setting title={t("CPU cores")} description={formatCount(system.cpu_count)} />
              <Setting title={t("Memory")} description={formatBytes(system.memory_total_bytes)} />
              <Setting
                title={t("IP filtering")}
                description={system.ip_filter_enabled ? t("Enabled") : t("Disabled")}
              />
              <Setting
                title={t("CLI status")}
                description={t("View service status from your terminal.")}
              >
                <code className="mono text-primary text-xs">{t("ddev hub-status")}</code>
              </Setting>
              <Setting title={t("Listen address")} description={system.public_url || "—"} />
            </>
          )}
        </div>
      )}
    </AdminGuard>
  );
}
export function Profile() {
  const { user, role, theme, setTheme, language, setLanguage, refreshMe } = useManager();
  const [name, setName] = useState(user?.name ?? "");
  const [profileSaving, setProfileSaving] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmation, setConfirmation] = useState("");
  const [passwordError, setPasswordError] = useState<string | null>(null);
  const [passwordSaving, setPasswordSaving] = useState(false);

  useEffect(() => {
    setName(user?.name ?? "");
  }, [user?.name]);

  async function saveProfile(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setProfileSaving(true);
    try {
      await apiFetch<ProfileResponse>("/api/profile", {
        method: "PUT",
        json: { name: name.trim(), language: language.toLowerCase() },
      });
      toast.success(t("Profile saved"));
      await refreshMe();
    } catch {
      toast.error(t("Unable to save profile"));
    } finally {
      setProfileSaving(false);
    }
  }

  async function changePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPasswordError(null);
    if (newPassword.length < 12) {
      setPasswordError(t("Password must be at least 12 characters."));
      return;
    }
    if (newPassword !== confirmation) {
      setPasswordError(t("Passwords do not match."));
      return;
    }
    if (newPassword === currentPassword) {
      setPasswordError(t("New password must be different from the current password."));
      return;
    }
    setPasswordSaving(true);
    try {
      await apiFetch<void>("/api/profile/password", {
        method: "POST",
        json: { current_password: currentPassword, new_password: newPassword },
      });
      setCurrentPassword("");
      setNewPassword("");
      setConfirmation("");
      toast.success(t("Password changed"));
      await refreshMe();
    } catch (error) {
      setPasswordError(passwordErrorMessage(error));
    } finally {
      setPasswordSaving(false);
    }
  }

  return (
    <>
      <PageTitle
        title={t("My profile")}
        description={t("Manage your profile and personal preferences.")}
      >
        <span className="tag">{t(role)}</span>
      </PageTitle>
      <div className="form-section">
        <div className="flex items-center gap-4 mb-8">
          <span className="avatar size-14 text-base">{initials(user?.name ?? "")}</span>
          <div>
            <h2>{user?.name || "—"}</h2>
            <p className="text-xs muted mt-1">{user?.email || "—"}</p>
          </div>
        </div>
        <form onSubmit={(event) => void saveProfile(event)}>
          <div className="form-grid">
            <Field label={t("Full name")}>
              <input
                required
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoComplete="name"
              />
            </Field>
            <Field label={t("Email address")}>
              <input type="email" value={user?.email ?? ""} readOnly aria-readonly="true" />
            </Field>
          </div>
          <Button size="sm" className="mt-5" type="submit" disabled={profileSaving}>
            <Save />
            {profileSaving ? t("Saving…") : t("Save profile")}
          </Button>
        </form>
        <h2 className="mt-10">{t("Preferences")}</h2>
        <Setting title={t("Appearance")} description={t("Choose your preferred interface theme.")}>
          <Select
            label={t("Theme preference")}
            value={theme}
            onChange={(v) => setTheme(v === "light" ? "light" : "dark")}
            options={["dark", "light"]}
          />
        </Setting>
        <Setting title={t("Language")} description={t("Preferred language for your account.")}>
          <Select
            label={t("Language preference")}
            value={language}
            onChange={(v) => setLanguage(v === "FR" ? "FR" : "EN")}
            options={["EN", "FR"]}
          />
        </Setting>
        <h2 className="mt-10">{t("Password")}</h2>
        <form className="mt-6" onSubmit={(event) => void changePassword(event)}>
          <div className="form-grid">
            <Field label={t("Current password")}>
              <input
                type="password"
                required
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                autoComplete="current-password"
              />
            </Field>
            <Field label={t("New password")}>
              <input
                type="password"
                required
                minLength={12}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                autoComplete="new-password"
              />
            </Field>
            <Field label={t("Confirm password")}>
              <input
                type="password"
                required
                minLength={12}
                value={confirmation}
                onChange={(e) => setConfirmation(e.target.value)}
                autoComplete="new-password"
              />
            </Field>
          </div>
          {passwordError && (
            <p role="alert" className="text-destructive text-sm">
              {passwordError}
            </p>
          )}
          <Button
            className="mt-4"
            variant="outline"
            size="sm"
            type="submit"
            disabled={passwordSaving}
            aria-busy={passwordSaving}
          >
            <KeyRound />
            {passwordSaving ? t("Updating password…") : t("Change password")}
          </Button>
        </form>
      </div>
    </>
  );
}
