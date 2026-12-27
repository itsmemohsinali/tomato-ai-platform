# Admin UI

Next.js (App Router) + TypeScript + Tailwind + Recharts, Lucide icons and the Lexend font (self-hosted). See the full guide (`docs/GUIDE.md`), "Admin UI".

```bash
npm ci
TOMATO_CONTROL_PLANE_URL=http://127.0.0.1:8001 TOMATO_AGENT_URL=http://127.0.0.1:8010 npm run dev
npm run lint && npm run typecheck && npm run format:check && npm run build
```

Sign in with `TOMATO_ADMIN_USERNAME` and `TOMATO_ADMIN_PASSWORD`. The browser never sees the admin
token: on a match, sign-in stores the server's `TOMATO_ADMIN_TOKEN` in an httpOnly, SameSite=Strict cookie,
and every call to the control plane or the refund agent goes through this app's server routes
under `/bff/*`, which add the token.

## Look and feel

Every screen takes its look from two places, so a change there reaches all of them:

- `src/app/globals.css`: the design tokens (colours, text sizes, radii, shadows). Tailwind's own
  palettes are switched off, so a raw colour such as `bg-red-500` has no effect.
- `src/components/ui/`: the components (buttons, fields, cards, tables, badges, notices, dialogs,
  small charts). Import them from `@/components/ui`. Lint refuses raw `<button>`, `<input>`,
  `<select>`, `<textarea>`, `<table>` and `<dialog>` elements in `src/app`.
