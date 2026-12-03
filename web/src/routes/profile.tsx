import { createFileRoute } from "@tanstack/react-router";
import { Profile } from "@/components/manager/settings";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/profile")({
  head: () => pageHead("My profile", "Manage your DDEV Hub profile and personal preferences."),
  component: Profile,
});
