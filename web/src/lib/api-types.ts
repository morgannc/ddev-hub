export type ApiService = {
  name: string;
  service?: string | null;
  status?: string;
  health?: string | null;
  url?: string | null;
  ports?: string[];
};

export type ApiProject = {
  name: string;
  approot: string;
  status: string;
  self: boolean;
  outside_root: boolean;
  cpu_percent: number;
  memory_mb: number;
  disk_bytes: number;
  disk_label: string;
  type: string;
  cms: string;
  cms_version: string;
  php_version: string;
  webserver: string;
  database: string;
  branch: string;
  last_commit_at?: string | null;
  last_activity?: string | null;
  urls: string[];
  mailpit_url: string | null;
  docroot: string;
  tags: string[];
  owner: string;
  last_seen: string | null;
  services?: ApiService[];
  container_count?: number;
};

export type ApiJob = {
  id: string;
  type: string;
  project: string;
  status: string;
  user_id: number | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
  exit_code: number | null;
  log_path: string | null;
  error: string | null;
};

export type ApiAuditEntry = {
  id: number;
  at: string;
  user_id: number | null;
  user_email: string | null;
  ip: string;
  action: string;
  target: string;
  result: string;
  details: Record<string, unknown>;
};

export type ApiAuditResponse = {
  entries: ApiAuditEntry[];
  total: number;
};

export type ApiKpis = {
  total: number;
  running: number;
  stopped: number;
  degraded: number;
  missing: number;
  jobs_running: number;
  jobs_queued: number;
};

export type ApiAlert = {
  code: string;
  severity: string;
  params: Record<string, unknown>;
};

export type ApiDisk = {
  mount: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent: number;
};

export type ApiHostPoint = {
  timestamp: string;
  cpu_percent: number;
  memory_total_bytes: number;
  memory_used_bytes: number;
  memory_available_bytes: number;
  memory_percent: number;
  load_average: number[];
  disks: ApiDisk[];
};

export type ApiProjectPoint = {
  timestamp?: string;
  cpu_percent: number;
  memory_mb: number;
  container_count?: number;
};

export type ApiDashboard = {
  kpis: ApiKpis;
  alerts: ApiAlert[];
  recent_activity: ApiAuditEntry[];
  running_jobs: ApiJob[];
  host: ApiHostPoint | null;
  agent_connected: boolean;
};

export type ApiUser = {
  id: number;
  email: string;
  name: string;
  role: string;
  language: string;
  active: boolean;
  must_change_password: boolean;
  last_login_at: string | null;
  created_at: string;
};

export type ApiUserCreated = ApiUser & {
  temporary_password: string;
};

export type ApiRolePermission = {
  key: string;
  admin: boolean;
  viewer: boolean;
};

export type ApiRolesResponse = {
  permissions: ApiRolePermission[];
};

export type ApiBulkError = { project: string; code: string };

export type ApiBulkResponse = {
  jobs: ApiJob[];
  errors?: ApiBulkError[];
};

export type ApiSettings = {
  excluded_projects: string[];
};

export type ApiSystemInfo = {
  hub_version: string;
  agent: "ok" | "down";
  ddev_version: string | null;
  docker_version: string | null;
  os: string | null;
  hostname: string | null;
  cpu_count: number | null;
  memory_total_bytes: number | null;
  memory_available_bytes: number | null;
  load_average: number[] | null;
  ip_filter_enabled: boolean;
  public_url: string;
  exposure_warning: boolean;
};

export type ProjectsResponse = { projects: ApiProject[] };
export type JobsResponse = { jobs: ApiJob[] };
export type HostMetricsResponse = {
  range?: string;
  seconds?: number;
  points: ApiHostPoint[];
};

export type ProjectMetricsResponse = {
  range?: string;
  seconds?: number;
  points: ApiProjectPoint[];
};

export type ProjectActivityResponse = {
  audit: ApiAuditEntry[];
  jobs: ApiJob[];
};
