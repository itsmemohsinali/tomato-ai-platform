import type { NextRequest } from "next/server";

/**
 * Whether a write comes from a page of this app. Compares the Origin header with the Host the
 * browser used (kept by the reverse proxy), not with the server's own bind address.
 */
export function sameOrigin(request: NextRequest): boolean {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host");
  if (!origin || !host) {
    return false;
  }
  try {
    return new URL(origin).host === host;
  } catch {
    return false;
  }
}
