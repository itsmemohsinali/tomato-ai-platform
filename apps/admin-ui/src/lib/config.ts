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

/** The sign-in pair and the admin token it unlocks; null when the login is not configured. */
export function adminLogin(): { username: string; password: string; token: string } | null {
  const username = process.env.TOMATO_ADMIN_USERNAME ?? "";
  const password = process.env.TOMATO_ADMIN_PASSWORD ?? "";
  const token = process.env.TOMATO_ADMIN_TOKEN ?? "";
  return username && password && token ? { username, password, token } : null;
}

/** The sign-in pair to print on the login page; only a public demo turns this on. */
export function testLogin(): { username: string; password: string } | null {
  const login = process.env.TOMATO_UI_SHOW_TEST_LOGIN === "true" ? adminLogin() : null;
  return login && { username: login.username, password: login.password };
}
