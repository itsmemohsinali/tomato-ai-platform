import "server-only";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { agentUrl, controlPlaneUrl } from "@/lib/config";
import { SESSION_COOKIE } from "@/lib/session";
import type { TeamName } from "@/lib/types";

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
  ) {
    super(message);
  }
}

const TIMEOUT_MS = 15_000;

async function adminToken(): Promise<string> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) {
    redirect("/login");
  }
  return token;
}

export async function errorFrom(response: Response): Promise<ApiError> {
  const body: unknown = await response.json().catch(() => null);
  if (body && typeof body === "object" && "error" in body) {
    const error = (body as { error: { code?: unknown; message?: unknown } }).error;
    return new ApiError(
      response.status,
      String(error.code ?? "error"),
      String(error.message ?? ""),
    );
  }
  return new ApiError(response.status, "error", `Request failed with status ${response.status}.`);
}

/** Server-side call to the control plane's admin API with the signed-in admin's token. */
export async function controlPlane<T>(path: string, init: RequestInit = {}): Promise<T> {
  const token = await adminToken();
  const response = await fetch(`${controlPlaneUrl()}/api/v1${path}`, {
    ...init,
    cache: "no-store",
    signal: AbortSignal.timeout(TIMEOUT_MS),
    headers: { ...init.headers, Authorization: `Bearer ${token}` },
  });
  if (response.status === 401) {
    redirect("/login?expired=1");
  }
  if (!response.ok) {
    throw await errorFrom(response);
  }
  return (response.status === 204 ? undefined : await response.json()) as T;
}

/** Server-side call to the refund agent, which sits behind the admin login. */
export async function agent<T>(path: string): Promise<T> {
  await adminToken();
  const response = await fetch(`${agentUrl()}/agent${path}`, {
    cache: "no-store",
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!response.ok) {
    throw await errorFrom(response);
  }
  return (await response.json()) as T;
}

/** The value, or null when the trace store is unavailable (the page shows a notice instead). */
export async function analytics<T>(load: () => Promise<T>): Promise<T | null> {
  try {
    return await load();
  } catch (error) {
    if (error instanceof ApiError && error.code === "analytics_unavailable") {
      return null;
    }
    throw error;
  }
}

/** The first teams by name for a team picker, and the selected team when it exists. */
export async function teamChoices(
  selectedId: string | undefined,
): Promise<{ teams: TeamName[]; selected: TeamName | undefined }> {
  const { teams } = await controlPlane<{ teams: TeamName[] }>("/team-names");
  const listed = teams.find((team) => team.id === selectedId);
  if (listed || !selectedId) {
    return { teams, selected: listed };
  }
  try {
    const { id, name } = await controlPlane<TeamName>(`/teams/${selectedId}`);
    return { teams, selected: { id, name } };
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      return { teams, selected: undefined };
    }
    throw error;
  }
}
