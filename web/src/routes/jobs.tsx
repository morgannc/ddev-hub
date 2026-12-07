import { createFileRoute } from "@tanstack/react-router";
import { Jobs } from "@/components/manager/operations";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/jobs")({
  head: () =>
    pageHead("Jobs", "Monitor queued DDEV operations, progress, and live operation logs."),
  component: Jobs,
});
