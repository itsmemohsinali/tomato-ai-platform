import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { controlPlaneUrl } from "@/lib/config";
import { sameOrigin } from "@/lib/origin";
import { SESSION_COOKIE } from "@/lib/session";

const SESSION_HOURS = 12;

// Behind Caddy the browser speaks https and the proxy forwards plain http, so the forwarded
// protocol decides; a local http run must not get a cookie the browser would never send back.
function servedOverHttps(request: NextRequest): boolean {
  return (
    request.headers.get("x-forwarded-proto") === "https" || request.nextUrl.protocol === "https:"
  );
}

/** Sign in: the token is checked against the control plane, then kept in an httpOnly cookie. */
export async function POST(request: NextRequest) {
  if (!sameOrigin(request)) {
    return NextResponse.json(
      { error: { code: "cross_origin", message: "Wrong origin." } },
      { status: 403 },
    );
  }
  const body: unknown = await request.json().catch(() => null);
  const token =
    body && typeof body === "object" && "token" in body && typeof body.token === "string"
      ? body.token.trim()
      : "";
  if (!token || token.length > 512) {
    return NextResponse.json(
      { error: { code: "invalid_request", message: "Enter the admin token." } },
      { status: 422 },
    );
  }
  let check: Response;
  try {
    check = await fetch(`${controlPlaneUrl()}/api/v1/whoami`, {
      headers: { authorization: `Bearer ${token}` },
      cache: "no-store",
      signal: AbortSignal.timeout(10_000),
    });
  } catch {
    return NextResponse.json(
      { error: { code: "backend_unreachable", message: "The control plane did not answer." } },
      { status: 502 },
    );
  }
  if (!check.ok) {
    return NextResponse.json(
      { error: { code: "invalid_admin_token", message: "That token was not accepted." } },
      { status: 401 },
    );
  }
  (await cookies()).set(SESSION_COOKIE, token, {
    httpOnly: true,
    sameSite: "strict",
    secure: servedOverHttps(request),
    path: "/",
    maxAge: SESSION_HOURS * 3600,
  });
  return new NextResponse(null, { status: 204 });
}

/** Sign out. */
export async function DELETE(request: NextRequest) {
  if (!sameOrigin(request)) {
    return NextResponse.json(
      { error: { code: "cross_origin", message: "Wrong origin." } },
      { status: 403 },
    );
  }
  (await cookies()).delete(SESSION_COOKIE);
  return new NextResponse(null, { status: 204 });
}
