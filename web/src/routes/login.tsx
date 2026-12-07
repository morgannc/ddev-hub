import { createFileRoute } from "@tanstack/react-router";
import { Login } from "@/components/manager/auth";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/login")({
  head: () => pageHead("Sign in", "Sign in to your DDEV Hub development environment."),
  component: Login,
});
