import "server-only";

function required(name: string): string {
  const value = process.env[name];
  if (!value) {
    throw new Error(`${name} is not set`);
  }
  return value.replace(/\/+$/, "");
}

// Read on each call, not at import, so `next build` works without the runtime settings.
export const controlPlaneUrl = (): string => required("TOMATO_CONTROL_PLANE_URL");
export const agentUrl = (): string => required("TOMATO_AGENT_URL");
export const mockProviders = (): boolean => process.env.TOMATO_UI_MOCK_PROVIDERS === "true";
