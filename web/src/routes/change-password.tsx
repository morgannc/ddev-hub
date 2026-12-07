import { createFileRoute } from "@tanstack/react-router";
import { PasswordChange } from "@/components/manager/auth";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/change-password")({
  head: () =>
    pageHead("Change password", "Choose a new password for your DDEV Hub development environment."),
  component: PasswordChange,
});
