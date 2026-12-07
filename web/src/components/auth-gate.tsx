import type { ReactNode } from "react";
import { Navigate, useRouterState } from "@tanstack/react-router";
import { t } from "@/lib/i18n";
import { Logo } from "@/components/manager/common";
import { useManager } from "@/components/manager/store";

export function AuthGate({ children }: { children: ReactNode }) {
  const path = useRouterState({ select: (state) => state.location.pathname });
  const { authLoading, user, mustChangePassword } = useManager();

  if (authLoading) {
    return (
      <div className="auth-page" role="status" aria-live="polite">
        <Logo />
        <div className="auth-card">
          <p>{t("Checking your session…")}</p>
        </div>
      </div>
    );
  }

  if (!user && path !== "/login") return <Navigate to="/login" />;
  if (user && path === "/login") return <Navigate to="/" />;
  if (user && mustChangePassword && path !== "/change-password") {
    return <Navigate to="/change-password" />;
  }
  if (user && !mustChangePassword && path === "/change-password") return <Navigate to="/" />;

  return <>{children}</>;
}
