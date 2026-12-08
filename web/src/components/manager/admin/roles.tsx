import { useQuery } from "@tanstack/react-query";
import { t } from "@/lib/i18n";
import { PageTitle, Empty, CheckValue } from "../common";
import { useManager } from "../store";
import { canAdmin, permissions } from "@/lib/domain";
import { apiFetch } from "@/lib/api";
import type { ApiRolesResponse } from "@/lib/api-types";
import { AdminGuard } from "./guard";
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
