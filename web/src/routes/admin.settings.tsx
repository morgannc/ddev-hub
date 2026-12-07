import { createFileRoute } from "@tanstack/react-router";
import { Settings } from "@/components/manager/settings";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/admin/settings")({
  head: () =>
    pageHead("Settings", "Configure DDEV project detection and view DDEV Hub system information."),
  component: Settings,
});
