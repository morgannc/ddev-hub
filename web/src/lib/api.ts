export type Role = "admin" | "viewer";

export type Permission =
  | "projects.view"
  | "projects.logs"
  | "projects.control"
  | "projects.meta"
  | "jobs.view"
  | "jobs.cancel"
  | "users.manage"
  | "settings.manage"
  | "audit.view";

export type UserPublic = {
  id: number;
  email: string;
  name: string;
  role: Role;
  language: string;
  active: boolean;
  must_change_password: boolean;
};

export type MeResponse = {
  user: UserPublic | null;
  role: Role | null;
  permissions: Permission[];
  must_change_password: boolean;
  has_admin: boolean;
  default_language: string;
};

export type ProfileResponse = {
  user: UserPublic;
  permissions: Permission[];
};

export type LoginPayload = {
  email: string;
  password: string;
};

export type PasswordChangePayload = {
  current_password: string;
  new_password: string;
};

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly params: Record<string, unknown>;
  readonly retryAfterSeconds: number | null;

  constructor(
    status: number,
    code: string,
    params: Record<string, unknown> = {},
    retryAfterSeconds: number | null = null,
  ) {
    super(code);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.params = params;
    this.retryAfterSeconds = retryAfterSeconds;
  }
}

export function parseRetryAfter(value: string | null): number | null {
  if (value === null) return null;
  const trimmed = value.trim();
  if (!trimmed) return null;
  if (/^\d+$/.test(trimmed)) return Number(trimmed);
  const date = Date.parse(trimmed);
  if (Number.isNaN(date)) return null;
  return Math.max(0, Math.ceil((date - Date.now()) / 1000));
}

export function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const prefix = `${name}=`;
  for (const part of document.cookie.split(";")) {
    const entry = part.trim();
    if (!entry.startsWith(prefix)) continue;
    const value = entry.slice(prefix.length);
    try {
      return decodeURIComponent(value);
    } catch {
      return value;
    }
  }
  return "";
}

export function csrfToken(): string {
  return readCookie("hub_csrf");
}

type ApiFetchOptions = RequestInit & { json?: unknown };

async function readError(response: Response): Promise<{
  code: string;
  params: Record<string, unknown>;
}> {
  try {
    const payload = (await response.json()) as unknown;
    if (payload && typeof payload === "object" && "error" in payload) {
      const error = (payload as { error?: unknown }).error;
      if (error && typeof error === "object") {
        const code = (error as { code?: unknown }).code;
        const params = (error as { params?: unknown }).params;
        return {
          code: typeof code === "string" && code ? code : "web.http_error",
          params:
            params && typeof params === "object" && !Array.isArray(params)
              ? (params as Record<string, unknown>)
              : {},
        };
      }
    }
  } catch {
    return { code: "web.http_error", params: {} };
  }
  return { code: "web.http_error", params: {} };
}

export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const { json, ...init } = options;
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);

  if (json !== undefined) headers.set("Content-Type", "application/json");
  if (method !== "GET" && method !== "HEAD") {
    headers.set("X-CSRF-Token", csrfToken());
  }

  const request: RequestInit = {
    ...init,
    method,
    headers,
    credentials: "include",
  };
  if (json !== undefined) request.body = JSON.stringify(json);

  let response: Response;
  try {
    response = await fetch(path, request);
  } catch {
    throw new ApiError(0, "web.network_error");
  }

  if (response.status === 204) return undefined as T;

  if (!response.ok) {
    const { code, params } = await readError(response);
    throw new ApiError(
      response.status,
      code,
      params,
      parseRetryAfter(response.headers.get("retry-after")),
    );
  }

  try {
    return (await response.json()) as T;
  } catch {
    return undefined as T;
  }
}

export async function downloadFile(path: string, filename: string): Promise<void> {
  let response: Response;
  try {
    response = await fetch(path, { credentials: "include" });
  } catch {
    throw new ApiError(0, "web.network_error");
  }

  if (!response.ok) {
    const { code, params } = await readError(response);
    throw new ApiError(
      response.status,
      code,
      params,
      parseRetryAfter(response.headers.get("retry-after")),
    );
  }

  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.click();
  URL.revokeObjectURL(url);
}
