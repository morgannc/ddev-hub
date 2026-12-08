import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { t, toast } from "@/lib/i18n";
import { Download, Search } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageTitle, Select, Empty } from "../common";
import { useManager } from "../store";
import { canAdmin } from "@/lib/domain";
import { apiFetch, downloadFile } from "@/lib/api";
import type { ApiAuditResponse, ApiUser } from "@/lib/api-types";
import { AdminGuard } from "./guard";
import { errorMessage } from "./helpers";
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
