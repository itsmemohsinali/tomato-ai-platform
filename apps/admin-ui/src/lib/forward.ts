import "server-only";

import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { sameOrigin } from "@/lib/origin";
import { SESSION_COOKIE } from "@/lib/session";

const TIMEOUT_MS = 30_000;
const PASSED_HEADERS = ["content-type", "content-length"];

function error(status: number, code: string, message: string): NextResponse {
  return NextResponse.json({ error: { code, message, param: null } }, { status });
}

/**
 * Forwards a browser request to a backend, adding the admin token on the server.
 *
 * The token stays in an httpOnly cookie, so page JavaScript never holds it and the backends
 * need no CORS. Writes must come from this origin: SameSite=Strict already stops cross-site
 * cookies, and the Origin check is a second line in case a browser gets that wrong.
 */
export async function forward(
  request: NextRequest,
  target: string,
  segments: string[],
  withToken: boolean,
): Promise<NextResponse> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) {
    return error(401, "not_signed_in", "Sign in first.");
  }
  if (request.method !== "GET" && !sameOrigin(request)) {
    return error(403, "cross_origin", "Requests must come from the admin UI itself.");
  }
  // Each segment is encoded on its own, so `..` or `%2F` cannot leave the target's prefix.
  const path = segments.map(encodeURIComponent).join("/");
  const headers = new Headers();
  for (const name of PASSED_HEADERS) {
    const value = request.headers.get(name);
    if (value) {
      headers.set(name, value);
    }
  }
  if (withToken) {
    headers.set("authorization", `Bearer ${token}`);
  }
  let response: Response;
  try {
    response = await fetch(`${target}/${path}${request.nextUrl.search}`, {
      method: request.method,
      headers,
      body: ["GET", "HEAD"].includes(request.method) ? undefined : await request.arrayBuffer(),
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    return error(502, "backend_unreachable", "The service behind the admin UI did not answer.");
  }
  if (response.status === 204) {
    return new NextResponse(null, { status: 204 });
  }
  return new NextResponse(await response.arrayBuffer(), {
    status: response.status,
    headers: { "content-type": response.headers.get("content-type") ?? "application/json" },
  });
}
