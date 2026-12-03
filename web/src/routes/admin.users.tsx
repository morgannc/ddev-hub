import { createFileRoute } from "@tanstack/react-router";
import { Users } from "@/components/manager/admin";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/admin/users")({
  head: () => pageHead("Users", "Manage users and their roles in DDEV Hub."),
  component: Users,
});
