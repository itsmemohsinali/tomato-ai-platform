import type { NextRequest } from "next/server";

import { agentUrl } from "@/lib/config";
import { forward } from "@/lib/forward";

type Context = RouteContext<"/bff/agent/[...path]">;

async function handle(request: NextRequest, context: Context) {
  const { path } = await context.params;
  return forward(request, `${agentUrl()}/agent`, path, false);
}

export { handle as GET, handle as POST };
