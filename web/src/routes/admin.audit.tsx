import { createFileRoute } from "@tanstack/react-router";
import { Audit } from "@/components/manager/admin";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/admin/audit")({
  head: () => pageHead("Audit log", "Review and export actions recorded by DDEV Hub."),
  component: Audit,
});
