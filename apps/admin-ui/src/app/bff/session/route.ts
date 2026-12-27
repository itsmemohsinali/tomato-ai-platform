import { createHash, timingSafeEqual } from "node:crypto";

import { cookies } from "next/headers";
import { NextResponse, type NextRequest } from "next/server";

import { adminLogin, controlPlaneUrl } from "@/lib/config";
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

// Hashing first gives both sides the same length, so the comparison takes the same time
// whatever was typed.
function sameText(typed: string, expected: string): boolean {
  const digest = (text: string) => createHash("sha256").update(text).digest();
  return timingSafeEqual(digest(typed), digest(expected));
}

function field(body: unknown, name: string): string {
  if (body && typeof body === "object" && name in body) {
    const value = (body as Record<string, unknown>)[name];
    return typeof value === "string" ? value : "";
  }
  return "";
}

/**
 * Sign in with a username and password. On a match, the admin token from this server's own
 * settings is checked against the control plane, then kept in an httpOnly cookie.
 */
export async function POST(request: NextRequest) {
  if (!sameOrigin(request)) {
    return NextResponse.json(
      { error: { code: "cross_origin", message: "Wrong origin." } },
      { status: 403 },
    );
  }
  const body: unknown = await request.json().catch(() => null);
  const username = field(body, "username").trim();
  const password = field(body, "password");
  if (!username || !password || username.length > 256 || password.length > 256) {
    return NextResponse.json(
      { error: { code: "invalid_request", message: "Enter the username and password." } },
      { status: 422 },
    );
  }
  const login = adminLogin();
  if (!login) {
    return NextResponse.json(
      { error: { code: "login_not_configured", message: "Sign-in is not set up on this server." } },
      { status: 503 },
    );
  }
  // Both checks always run, so the answer does not tell which of the two was wrong.
  const userOk = sameText(username, login.username);
  const passwordOk = sameText(password, login.password);
  if (!userOk || !passwordOk) {
    return NextResponse.json(
      { error: { code: "invalid_login", message: "Wrong username or password." } },
      { status: 401 },
    );
  }
  const token = login.token;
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
      {
        error: {
          code: "admin_token_rejected",
          message: "The control plane refused this server's admin token.",
        },
      },
      { status: 502 },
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
