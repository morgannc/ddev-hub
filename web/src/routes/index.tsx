import { createFileRoute } from "@tanstack/react-router";
import { Dashboard } from "@/components/manager/dashboard";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/")({
  head: () =>
    pageHead(
      "Overview",
      "Monitor your DDEV development server, live project resources, running jobs, and team activity.",
    ),
  component: Dashboard,
});
