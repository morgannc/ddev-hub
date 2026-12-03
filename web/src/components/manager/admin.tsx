import { useState } from "react";
import { Link } from "@tanstack/react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { t, toast } from "@/lib/i18n";
import {
  Ban,
  ChevronRight,
  Copy,
  Download,
  KeyRound,
  MoreHorizontal,
  Pencil,
  Search,
  Shield,
  Trash2,
  UserPlus,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle, DialogDescription } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuTrigger,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
} from "@/components/ui/dropdown-menu";
import { PageTitle, Select, Field, Empty, CheckValue, Forbidden } from "./common";
import { useManager } from "./store";
import { canAdmin, permissions, type Role } from "@/lib/domain";
import { apiFetch, downloadFile, ApiError } from "@/lib/api";
import type { ApiAuditResponse, ApiRolesResponse, ApiUser, ApiUserCreated } from "@/lib/api-types";
export function AdminGuard({ children }: { children: React.ReactNode }) {
  const { role } = useManager();
  if (canAdmin(role)) return children;
  return <Forbidden />;
}
function mapRole(role: string): Role {
  return role.toLowerCase() === "admin" ? "Admin" : "Viewer";
}

function apiRole(role: Role): "admin" | "viewer" {
  return role === "Admin" ? "admin" : "viewer";
}

function mapLanguage(language: string): string {
  return language.toLowerCase() === "fr" ? "French" : "English";
}

function apiLanguage(language: string): "en" | "fr" {
  return language === "French" ? "fr" : "en";
}

function formatLastLogin(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString();
}

function errorMessage(error: unknown, duplicateEmail = false): string {
  if (error instanceof ApiError) {
    if (error.status === 409)
      return duplicateEmail
        ? "A user with this email already exists."
        : "This change conflicts with the server state.";
    if (error.status === 401) return "Your session has expired. Please sign in again.";
    if (error.status === 403) return "You do not have permission to perform this action.";
    if (error.status === 422) return "Check the form values and try again.";
  }
  return "Something went wrong. Please try again.";
}

export function Users() {
  const { confirm, role } = useManager();
  const queryClient = useQueryClient();
  const usersQuery = useQuery({
    queryKey: ["users"],
    queryFn: () => apiFetch<ApiUser[]>("/api/users"),
    enabled: canAdmin(role),
  });
  const users = usersQuery.data ?? [];
  const [search, setSearch] = useState("");
  const [roleFilter, setRoleFilter] = useState("All roles");
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<ApiUser | null>(null);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [newRole, setNewRole] = useState<Role>("Viewer");
  const [languageValue, setLanguageValue] = useState("English");
  const [active, setActive] = useState(true);
  const [tempPassword, setTempPassword] = useState<string | null>(null);
  const [tempOpen, setTempOpen] = useState(false);
  const filtered = users.filter(
    (u) =>
      `${u.name} ${u.email}`.toLowerCase().includes(search.toLowerCase()) &&
      (roleFilter === "All roles" || mapRole(u.role) === roleFilter),
  );

  async function refresh() {
    await queryClient.invalidateQueries({ queryKey: ["users"] });
  }

  function create() {
    setEditing(null);
    setEmail("");
    setName("");
    setNewRole("Viewer");
    setLanguageValue("English");
    setActive(true);
    setOpen(true);
  }

  function edit(user: ApiUser) {
    setEditing(user);
    setEmail(user.email);
    setName(user.name);
    setNewRole(mapRole(user.role));
    setLanguageValue(mapLanguage(user.language));
    setActive(user.active);
    setOpen(true);
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try {
      if (editing) {
        await apiFetch<ApiUser>(`/api/users/${editing.id}`, {
          method: "PUT",
          json: {
            name,
            role: apiRole(newRole),
            language: apiLanguage(languageValue),
            active,
          },
        });
        toast.success("User updated");
      } else {
        const created = await apiFetch<ApiUserCreated>("/api/users", {
          method: "POST",
          json: {
            email,
            name,
            role: apiRole(newRole),
            language: apiLanguage(languageValue),
          },
        });
        setTempPassword(created.temporary_password);
        setTempOpen(true);
        toast.success("User created");
      }
      setOpen(false);
      await refresh();
    } catch (error) {
      toast.error(errorMessage(error, !editing));
    }
  }

  async function resetPassword(user: ApiUser) {
    try {
      const result = await apiFetch<ApiUserCreated>(`/api/users/${user.id}/reset-password`, {
        method: "POST",
      });
      setTempPassword(result.temporary_password);
      setTempOpen(true);
      toast.success("Password reset");
      await refresh();
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  function revokeSessions(user: ApiUser) {
    confirm(t("Revoke all sessions?"), t(`${user.name} will need to sign in again.`), () => {
      void (async () => {
        try {
          await apiFetch<void>(`/api/users/${user.id}/revoke-sessions`, { method: "POST" });
          toast.success("Sessions revoked");
          await refresh();
        } catch (error) {
          toast.error(errorMessage(error));
        }
      })();
    });
  }

  async function toggleActive(user: ApiUser) {
    try {
      await apiFetch<ApiUser>(`/api/users/${user.id}`, {
        method: "PUT",
        json: {
          name: user.name,
          role: user.role,
          language: user.language,
          active: !user.active,
        },
      });
      toast.success(user.active ? "User disabled" : "User enabled");
      await refresh();
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  function deleteUser(user: ApiUser) {
    confirm(t("Delete user?"), t("This permanently removes the account."), () => {
      void (async () => {
        try {
          await apiFetch<void>(`/api/users/${user.id}`, { method: "DELETE" });
          toast.success("User deleted");
          await refresh();
        } catch (error) {
          toast.error(errorMessage(error));
        }
      })();
    });
  }

  async function copyPassword() {
    if (!tempPassword) return;
    try {
      await navigator.clipboard.writeText(tempPassword);
      toast.success("Password copied");
    } catch {
      toast.error("Could not copy password");
    }
  }

  return (
    <AdminGuard>
      <PageTitle title={t("Users")} description={t("Manage users and their roles.")}>
        <Button size="sm" onClick={create}>
          <UserPlus />
          {t("Create user")}
        </Button>
      </PageTitle>
      <div className="filters">
        <div className="search-input">
          <Search />
          <input
            aria-label={t("Search users")}
            placeholder={t("Search team members…")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <Select
          label={t("Filter user roles")}
          value={roleFilter}
          onChange={setRoleFilter}
          options={["All roles", "Admin", "Viewer"]}
        />
        <span className="ml-auto text-xs muted">{t(`${users.length} team members`)}</span>
      </div>
      <section className="panel">
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t("User")}</th>
                <th>{t("Role")}</th>
                <th>{t("Last login")}</th>
                <th>{t("Status")}</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {filtered.map((u, i) => (
                <tr key={u.id}>
                  <td>
                    <div className="project-cell">
                      <span className={`avatar ${i % 2 ? "alt" : ""}`}>
                        {u.name
                          .split(" ")
                          .map((n) => n[0])
                          .join("")
                          .slice(0, 2)}
                      </span>
                      <div>
                        <strong className="font-medium">{t(u.name)}</strong>
                        <p className="text-[10px]">{t(u.email)}</p>
                      </div>
                    </div>
                  </td>
                  <td>
                    <span className={`tag ${mapRole(u.role) === "Admin" ? "text-primary" : ""}`}>
                      {t(mapRole(u.role))}
                    </span>
                  </td>
                  <td className="muted">{t(formatLastLogin(u.last_login_at))}</td>
                  <td>
                    <span
                      className={
                        u.active ? "text-success text-xs" : "text-muted-foreground text-xs"
                      }
                    >
                      {u.active ? t("Active") : t("Disabled")}
                    </span>
                  </td>
                  <td>
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Button
                          variant="ghost"
                          size="icon"
                          aria-label={`${t("Manage user")} ${u.name}`}
                        >
                          <MoreHorizontal />
                        </Button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">
                        <DropdownMenuItem onSelect={() => edit(u)}>
                          <Pencil />
                          {t("Edit user")}
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => void resetPassword(u)}>
                          <KeyRound />
                          {t("Reset password")}
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => revokeSessions(u)}>
                          <Shield />
                          {t("Revoke sessions")}
                        </DropdownMenuItem>
                        <DropdownMenuSeparator />
                        <DropdownMenuItem onSelect={() => void toggleActive(u)}>
                          <Ban />
                          {u.active ? t("Disable user") : t("Enable user")}
                        </DropdownMenuItem>
                        <DropdownMenuItem onSelect={() => deleteUser(u)}>
                          <Trash2 />
                          {t("Delete user")}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!filtered.length && <Empty />}
        <div className="table-bottom">
          <span>
            {t(`${filtered.length} users · ${users.filter((u) => u.active).length} active`)}
          </span>
          <Link to="/admin/roles" className="link-action">
            {t("Manage roles")} <ChevronRight size={12} />
          </Link>
        </div>
      </section>
      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className={editing ? "edit-drawer" : ""}>
          <DialogTitle>{editing ? t("Edit user") : t("Create user")}</DialogTitle>
          <DialogDescription>
            {editing
              ? t("Update the user's details and access.")
              : t("Create a local account. A temporary password will be shown once.")}
          </DialogDescription>
          <form className="space-y-4" onSubmit={(e) => void submit(e)}>
            <Field label={t("Full name")}>
              <input value={name} onChange={(e) => setName(e.target.value)} required />
            </Field>
            <Field label={t("Email address")}>
              <input
                type="email"
                required
                readOnly={Boolean(editing)}
                placeholder={t("teammate@company.com")}
                value={email}
                onChange={(e) => setEmail(e.target.value)}
              />
            </Field>
            <Field label={t("Role")}>
              <Select
                label={t("User role")}
                value={newRole}
                onChange={(v) => {
                  if (v === "Admin" || v === "Viewer") setNewRole(v);
                }}
                options={["Admin", "Viewer"]}
              />
            </Field>
            <Field label={t("Language")}>
              <Select
                label={t("Language")}
                value={languageValue}
                onChange={setLanguageValue}
                options={["English", "French"]}
              />
            </Field>
            {editing && (
              <Field label={t("Active")}>
                <input
                  type="checkbox"
                  checked={active}
                  onChange={(e) => setActive(e.target.checked)}
                />
              </Field>
            )}
            <div className="flex justify-end gap-2 pt-4">
              <Button type="button" variant="outline" onClick={() => setOpen(false)}>
                {t("Cancel")}
              </Button>
              <Button type="submit">{editing ? t("Save changes") : t("Create user")}</Button>
            </div>
          </form>
        </DialogContent>
      </Dialog>
      <Dialog
        open={tempOpen}
        onOpenChange={(value) => {
          setTempOpen(value);
          if (!value) setTempPassword(null);
        }}
      >
        <DialogContent>
          <DialogTitle>{t("Temporary password")}</DialogTitle>
          <DialogDescription>
            {t("The password is shown only once. Copy it now and share it securely.")}
          </DialogDescription>
          <div className="flex gap-2 pt-4">
            <input readOnly value={tempPassword ?? ""} aria-label={t("Temporary password")} />
            <Button type="button" variant="outline" onClick={() => void copyPassword()}>
              <Copy />
              {t("Copy password")}
            </Button>
          </div>
          <div className="flex justify-end pt-4">
            <Button
              type="button"
              onClick={() => {
                setTempOpen(false);
                setTempPassword(null);
              }}
            >
              {t("Close")}
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </AdminGuard>
  );
}

export function Roles() {
  const { role } = useManager();
  const rolesQuery = useQuery({
    queryKey: ["roles"],
    queryFn: () => apiFetch<ApiRolesResponse>("/api/roles"),
    enabled: canAdmin(role),
  });
  const rows = rolesQuery.data?.permissions ?? [];
  return (
    <AdminGuard>
      <PageTitle
        title={t("Roles & permissions")}
        description={t("A clear view of what each team role can do.")}
      />
      <section className="panel">
        <div className="admin-notice">{t("Built-in roles apply to all projects.")}</div>
        <div className="table-wrap">
          <table className="permission-table">
            <thead>
              <tr>
                <th>{t("Permission")}</th>
                {(["Admin", "Viewer"] as const).map((r) => (
                  <th key={r}>
                    <span className="tag">{t(r)}</span>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((permission, i) => (
                <tr key={permission.key}>
                  <td>{t(permissions[i] ?? permission.key)}</td>
                  <td>
                    <CheckValue value={permission.admin} />
                  </td>
                  <td>
                    <CheckValue value={permission.viewer} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!rows.length && <Empty />}
      </section>
      <div className="grid md:grid-cols-2 gap-8 mt-8">
        {[
          ["Admin", "Full control over projects, team management, and system configuration."],
          ["Viewer", "Projects, metrics, and logs, with the ability to start and stop them."],
        ].map(([r, d]) => (
          <div key={r}>
            <h2 className="text-sm font-medium mb-2">{t(r)}</h2>
            <p className="text-xs text-muted-foreground leading-6">{t(d)}</p>
          </div>
        ))}
      </div>
    </AdminGuard>
  );
}
function formatAuditDate(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "medium",
    timeZone: "UTC",
  }).format(date);
}

function auditResultLabel(result: string): string {
  if (result === "success") return "Success";
  if (result === "failure") return "Failed";
  return result;
}

function uniqueValues(values: (string | null | undefined)[]): string[] {
  return Array.from(new Set(values.filter((value): value is string => Boolean(value)))).sort(
    (left, right) => left.localeCompare(right),
  );
}

export function Audit() {
  const { role } = useManager();
  const admin = canAdmin(role);
  const [search, setSearch] = useState("");
  const [user, setUser] = useState("All users");
  const [result, setResult] = useState("All results");
  const [action, setAction] = useState("All actions");

  const usersQuery = useQuery({
    queryKey: ["users"],
    queryFn: () => apiFetch<ApiUser[]>("/api/users"),
    enabled: admin,
  });

  const filters = new URLSearchParams();
  if (user !== "All users") filters.set("user", user);
  if (action !== "All actions") filters.set("action", action);
  const filterQuery = filters.toString();

  const auditQuery = useQuery({
    queryKey: ["audit", { user, action }],
    queryFn: () =>
      apiFetch<ApiAuditResponse>(`/api/audit?${filterQuery ? `${filterQuery}&` : ""}limit=200`),
    enabled: admin,
  });

  const entries = auditQuery.data?.entries ?? [];
  const total = auditQuery.data?.total ?? 0;
  const userOptions = uniqueValues([
    ...(usersQuery.data ?? []).map((item) => item.email),
    ...entries.map((entry) => entry.user_email),
  ]);
  const actionOptions = uniqueValues(entries.map((entry) => entry.action));
  const visible = entries.filter((entry) => {
    const query = search.toLowerCase();
    return (
      `${entry.action} ${entry.target}`.toLowerCase().includes(query) &&
      (result === "All results" || auditResultLabel(entry.result) === result)
    );
  });

  async function exportCsv() {
    try {
      await downloadFile(
        `/api/audit/export.csv${filterQuery ? `?${filterQuery}` : ""}`,
        "ddev-hub-audit.csv",
      );
      toast.success("Audit CSV exported");
    } catch (error) {
      toast.error(errorMessage(error));
    }
  }

  return (
    <AdminGuard>
      <PageTitle
        title={t("Audit log")}
        description={t("A complete record of actions across your server.")}
      >
        <Button variant="outline" size="sm" onClick={() => void exportCsv()}>
          <Download />
          {t("Export CSV")}
        </Button>
      </PageTitle>
      <div className="filters">
        <div className="search-input">
          <Search />
          <input
            aria-label={t("Search audit log")}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder={t("Search actions or projects…")}
          />
        </div>
        <Select
          label={t("Audit user")}
          value={user}
          onChange={setUser}
          options={["All users", ...userOptions]}
        />
        <Select
          label={t("Audit action")}
          value={action}
          onChange={setAction}
          options={["All actions", ...actionOptions]}
        />
        <Select
          label={t("Audit result")}
          value={result}
          onChange={setResult}
          options={["All results", "Success", "Failed"]}
        />
      </div>
      <section className="panel">
        {auditQuery.isPending ? (
          <Empty title="Loading…" description="Fetching audit entries." />
        ) : auditQuery.isError ? (
          <Empty
            title="Unable to load the audit log"
            description="Something went wrong. Please try again."
          />
        ) : (
          <>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>{t("Date & time (UTC)")}</th>
                    <th>{t("User")}</th>
                    <th>{t("Action")}</th>
                    <th>{t("Target")}</th>
                    <th>{t("IP address")}</th>
                    <th>{t("Result")}</th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((entry) => (
                    <tr key={entry.id}>
                      <td className="mono muted">{formatAuditDate(entry.at)}</td>
                      <td>{entry.user_email || t("System")}</td>
                      <td className="muted">{t(entry.action)}</td>
                      <td className="mono">{entry.target || "—"}</td>
                      <td className="mono muted">{entry.ip || "—"}</td>
                      <td>
                        <span
                          className={`text-xs ${
                            entry.result === "success"
                              ? "text-success"
                              : entry.result === "failure"
                                ? "text-destructive"
                                : "muted"
                          }`}
                        >
                          {t(auditResultLabel(entry.result))}
                        </span>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {!visible.length && <Empty />}
          </>
        )}
        <div className="table-bottom">
          <span>{t(`${visible.length} events`)}</span>
          <span>{t(`${total} total`)}</span>
        </div>
      </section>
    </AdminGuard>
  );
}
