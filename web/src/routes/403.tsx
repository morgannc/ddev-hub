import { createFileRoute } from "@tanstack/react-router";
import { Forbidden } from "@/components/manager/common";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/403")({
  head: () => pageHead("Forbidden", "You do not have permission to view this page in DDEV Hub."),
  component: Forbidden,
});
