import { createFileRoute } from "@tanstack/react-router";
import { Projects } from "@/components/manager/projects";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/projects")({
  head: () =>
    pageHead(
      "Projects",
      "Browse and control all detected DDEV projects with live resource metrics.",
    ),
  component: Projects,
});
