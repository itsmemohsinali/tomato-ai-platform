// Browser-side calls to this app's own `/bff/*` handlers; the server adds the admin token.

export type Outcome<T> = { ok: true; data: T } | { ok: false; message: string };

export async function send<T = unknown>(
  method: "POST" | "PUT" | "DELETE" | "GET",
  url: string,
  body?: unknown,
  contentType = "application/json",
): Promise<Outcome<T>> {
  let response: Response;
  try {
    response = await fetch(url, {
      method,
      headers: body === undefined ? undefined : { "content-type": contentType },
      body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
    });
  } catch {
    return { ok: false, message: "The admin UI server did not answer." };
  }
  // A 401 from sign-in itself means a wrong username or password, not an ended session: its
  // own message is shown below.
  if (response.status === 401 && url !== "/bff/session") {
    return { ok: false, message: "Your session ended. Reload the page to sign in again." };
  }
  if (response.status === 204) {
    return { ok: true, data: undefined as T };
  }
  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    const error =
      payload && typeof payload === "object" && "error" in payload
        ? (payload as { error: { message?: string; code?: string } }).error
        : null;
    return { ok: false, message: error?.message || error?.code || `Failed (${response.status}).` };
  }
  return { ok: true, data: payload as T };
}
