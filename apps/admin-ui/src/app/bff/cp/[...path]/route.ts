import type { NextRequest } from "next/server";

import { controlPlaneUrl } from "@/lib/config";
import { forward } from "@/lib/forward";

type Context = RouteContext<"/bff/cp/[...path]">;

async function handle(request: NextRequest, context: Context) {
  const { path } = await context.params;
  return forward(request, `${controlPlaneUrl()}/api/v1`, path, true);
}

export { handle as GET, handle as POST, handle as PUT, handle as DELETE };
