import { useManager } from "../store";
import { canAdmin } from "@/lib/domain";
import { Forbidden } from "../common";
export function AdminGuard({ children }: { children: React.ReactNode }) {
  const { role } = useManager();
  if (canAdmin(role)) return children;
  return <Forbidden />;
}
