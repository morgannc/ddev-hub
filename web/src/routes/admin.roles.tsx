import { createFileRoute } from "@tanstack/react-router";
import { Roles } from "@/components/manager/admin";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/admin/roles")({
  head: () =>
    pageHead("Roles & permissions", "Review administrator and viewer permissions in DDEV Hub."),
  component: Roles,
});
