import { createFileRoute } from "@tanstack/react-router";
import { ProjectDetail } from "@/components/manager/project-detail";
import { pageHead } from "@/lib/domain";
export const Route = createFileRoute("/projects_/$name")({
  validateSearch: (search: Record<string, unknown>): { tab?: string } =>
    typeof search["tab"] === "string" ? { tab: search["tab"] } : {},
  head: ({ params }) =>
    pageHead(params.name, `Resources, logs, and project configuration for ${params.name}.`),
  component: Detail,
});
function Detail() {
  const { name } = Route.useParams();
  const { tab } = Route.useSearch();
  const navigate = Route.useNavigate();
  return (
    <ProjectDetail
      name={name}
      tab={tab ?? "Overview"}
      changeTab={(tab) => {
        void navigate({ search: { tab } });
      }}
    />
  );
}
