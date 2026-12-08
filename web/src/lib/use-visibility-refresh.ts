import type { QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";

const CORE_QUERY_KEYS = [["me"], ["projects"], ["jobs"], ["dashboard"], ["metrics"]] as const;
const HIDDEN_REFRESH_THRESHOLD_MS = 15_000;
const REFRESH_COOLDOWN_MS = 5_000;

/**
 * Coordinates a single cache refresh when the tab returns from a long hidden
 * period or when the browser comes back online. Per-query focus/reconnect
 * refetching stays disabled on the QueryClient; this is the only refresh path.
 */
export function useVisibilityRefresh(queryClient: QueryClient): void {
  useEffect(() => {
    let hiddenAt: number | null = null;
    let lastRefreshAt = Number.NEGATIVE_INFINITY;

    const refresh = () => {
      const now = Date.now();
      if (now - lastRefreshAt < REFRESH_COOLDOWN_MS) return;
      lastRefreshAt = now;
      for (const queryKey of CORE_QUERY_KEYS) {
        void queryClient.invalidateQueries({ queryKey });
      }
    };

    const handleVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        hiddenAt = Date.now();
        return;
      }
      if (hiddenAt === null) return;
      const hiddenFor = Date.now() - hiddenAt;
      hiddenAt = null;
      if (hiddenFor >= HIDDEN_REFRESH_THRESHOLD_MS) refresh();
    };

    const handleOnline = () => refresh();

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("online", handleOnline);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("online", handleOnline);
    };
  }, [queryClient]);
}
