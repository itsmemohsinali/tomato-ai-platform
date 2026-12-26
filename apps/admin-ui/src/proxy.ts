import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "@/lib/session";

// An optimistic check only: the control plane verifies the token on every call.
export function proxy(request: NextRequest) {
  if (request.cookies.has(SESSION_COOKIE)) {
    return NextResponse.next();
  }
  if (request.nextUrl.pathname.startsWith("/bff/")) {
    return NextResponse.json(
      { error: { code: "not_signed_in", message: "Sign in first.", param: null } },
      { status: 401 },
    );
  }
  return NextResponse.redirect(new URL("/login", request.url));
}

export const config = {
  matcher: ["/((?!login|bff/session|_next/static|_next/image|favicon.ico).*)"],
};
