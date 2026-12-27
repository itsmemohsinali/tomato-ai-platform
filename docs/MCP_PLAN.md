# Bonus — MCP Server: Build Plan

The build plan for the MCP server (Phase 9 of `02_IMPLEMENTATION_PLAN.md`; design in `01_ARCHITECTURE.md` §5.20). **Status: built, tested and live at `/mcp` since 27 December 2026.** Result: §11.

> **Brief:** "An MCP server over the platform ('which team spent the most yesterday?')."
>
> **Graded on:** "Any bonus feature, working live": up to +30.

MCP (Model Context Protocol) is the standard way for an AI app to use outside tools. The AI app picks a tool, our server runs a fixed query and returns figures, and the AI app words the answer. Our server calls no model, so it needs no AI key.

---

## 1. Done when

1. On the live site, an AI app connected to `/mcp` answers "which team spent the most yesterday?" with the figure stored in ClickHouse.
2. A call without the right token gets 401 and no data.
3. No tool can change anything.
4. Everything that works today still works (§6): the 1,046 tests, the 19 end-to-end tests and the live site.

## 2. Design

```
AI app ──HTTPS + token──> Nginx ─> Caddy ─/mcp─> mcp-server ──read-only──> ClickHouse  (figures)
                                                           └──GET only──> control plane (names, budgets, health)
```

| # | Decision | Why |
|---|---|---|
| D1 | A separate service, `services/mcp_server` (package `tomato_mcp`), in its own container | A fault in it cannot reach the gateway, the control plane or the Admin UI |
| D2 | Official MCP Python SDK, Streamable HTTP, stateless, JSON responses | The standard transport for remote servers. No sessions to lose on a restart, no long connections through the proxies |
| D3 | Figures come straight from ClickHouse (`traces_minute`, the dashboard's table) | The admin API only knows "the last N hours", and "yesterday" in India starts at 18:30 UTC |
| D4 | Names, budgets, provider health and single requests come from the existing admin API | No second copy of that logic, and no Postgres password in this service |
| D5 | Its own secret, `TOMATO_MCP_TOKEN` (at least 32 characters), compared in constant time | It can be handed to an AI app and replaced without exposing the admin token |
| D6 | Compose profile `mcp`, like the refund agent | Normal update commands never start it or ask for its token |
| D7 | Days are Indian days (IST) | Budgets already reset by IST |

**A trade-off:** D4 means the service holds the admin token on the private network. Its client code can only send GET requests, a test proves it, and the token never appears in an answer or a log.

## 3. Tools

All are marked read-only. `period` is `today`, `yesterday`, `last_7_days`, `last_30_days` or `this_month`; `start` and `end` dates can be given instead, up to 400 days. `team` is a name or an id.

| Tool | Answers | Source |
|---|---|---|
| `spend_by_team(period, top)` | Which team spent the most yesterday? | ClickHouse |
| `spend_by_day(period, team?)` | How did spend change this week? | ClickHouse |
| `team_report(team, period)` | How is Support doing, and how much of its budget is used? Requests, ₹, tokens, errors, p50/p95 latency, cache hits | ClickHouse + admin API |
| `problem_requests(period, team?, kind)` | Which requests failed or were slowest? At most 20 | ClickHouse |
| `request_details(trace_id)` | What happened to this request, attempt by attempt? | Admin API |
| `provider_health()` | Is any AI provider down? | Admin API |
| `list_teams(search?)` | Which teams exist? At most 50 | Admin API |

Rules for every tool:
- Values are bound as typed parameters, never placed into the SQL text. There is no "run any SQL" tool.
- Money is returned in rupees, converted exactly from integer micro-INR.
- An unknown team, or a name that matches several, returns a clear message with the close matches.
- **An empty period says so and names the last day that has data.** The demo data gets older each day, so "yesterday" can be empty at the walkthrough.
- Traces hold no prompt or answer text, so no customer text can come out.

## 4. Safety

| Risk | Guard |
|---|---|
| Strangers read the data | 401 before any MCP processing; the service refuses to start without a token |
| Something is written | ClickHouse queries run with `readonly`; the admin API client has only a GET method |
| A heavy question slows the live site | 10 s query limit, a row limit, 256 MB memory limit, at most 4 queries at a time |
| DNS rebinding from a browser | The SDK's host check stays on; the public host name comes from `.env` |
| Secrets in logs | Only the tool name, duration and result status are logged |

## 5. What changes

**New files:** `services/mcp_server/` (`settings.py`, `auth.py`, `periods.py`, `figures.py` for ClickHouse, `platform_api.py` for the admin API, `tools.py`, `answers.py`, `main.py`) with its tests.

**Existing files. Additions only; no existing line of application code changes:**

| File | Addition | Effect on what runs today |
|---|---|---|
| `infra/docker-compose.yml` | Service `mcp-server`, profile `mcp` | None until the profile is named |
| `infra/docker/python-service.Dockerfile` | A build target | None on the other targets |
| `infra/caddy/Caddyfile` | `handle /mcp` before the Admin UI rule | Other paths keep their rules. If the service is down, only `/mcp` fails |
| `pyproject.toml`, `uv.lock` | The package and the SDK | Each image installs only its own package's libraries |
| `.env.example`, docs | The new settings and a guide | None |
| `infra/docker-compose.e2e.yml`, `infra/e2e.sh`, `tests/e2e/test_mcp.py` | The service in the temporary copy | None on the live site |

**Not touched:** the gateway, control plane, workers, Admin UI, database schemas and stored data. No migration.

## 6. Nothing existing breaks: the checks

Each gate must pass before the next step.

1. **Library versions:** after adding the SDK, `uv.lock` is compared with the current one. If the version of any existing library changes, the SDK's version is adjusted or it gets its own lock file.
2. **Diff:** no changes under `services/{gateway,control_plane,workers}`, `apps` or `libs`.
3. **All existing tests** pass again (1,046, plus the one known pub/sub failure), with ruff and `mypy --strict` clean.
4. **On the server, in the temporary copy:** `bash infra/e2e.sh` passes the 19 existing tests and the new MCP tests, through the real Caddyfile.
5. **Before the live proxy is touched:** Caddy validates the new file.
6. **After going live:** the login page, `/api/healthz` and the gateway still answer.

**Way back:** stop the `mcp-server` container; nothing depends on it. If the proxy misbehaves, restore the previous Caddyfile from Git and recreate the `caddy` container.

**Stop rule:** if gate 3 or 4 is not green by 10:00 PM on 27 December, the feature is not put live. The submission stays as it is now.

## 7. Build order

| Step | Work | Proof |
|---|---|---|
| 1 | Package, SDK, version check | Gate 1 |
| 2 | Periods in IST, settings, token check | Tests: day edges at 18:30 UTC, month start, bad ranges; missing, wrong and right token |
| 3 | ClickHouse figures | Tests on the real ClickHouse engine: totals per team and day equal the dashboard's; a write is refused |
| 4 | Admin API client and the seven tools | Tests: exact team, close matches, empty period, only GET is sent, no token in answers or logs |
| 5 | Container, Caddy route, e2e tests | A real MCP client lists the tools and asks for yesterday's top team |
| 6 | Full regression, guide, demo script | Gates 2 and 3 |
| 7 | Push to `main` in logical commits | Clean tree |
| 8 | Server: e2e, then live | Gates 4 to 6 |

## 8. Going live

The user runs this; exact commands come with the build:
1. `git pull`, then `bash infra/e2e.sh`.
2. Create the token on the server and add it to `.env` with the public host name. The token is never sent in chat.
3. Validate the Caddyfile.
4. Start `mcp-server` with `--build --no-deps`, then recreate `caddy`. The mounted file is replaced by `git pull`, so a reload alone would keep the old one. **The site is unreachable for a few seconds at this step.**
5. Check the site, then connect an AI app and ask the question from the brief.

## 9. Demo (1 minute)

1. "Which team spent the most yesterday?" → `spend_by_team`.
2. "How much of its budget is left?" → `team_report`.
3. "Show its slowest request and what happened." → `problem_requests`, then `request_details`.
4. Open the same request in the Admin UI: the figures match.

## 10. Not included

Any write action, asking for data by free-form SQL, users and roles (one token, as for the admin API), and OAuth sign-in. An AI app that can only connect with OAuth cannot be used; the client chosen for the demo must be able to send a token header.

## 11. Build result

- **Gate 1 passed:** no library that was already used changed its version.
- **Gate 2 passed:** no change under `services/{gateway,control_plane,workers}`, `apps` or `libs`; no migration.
- **Gate 3 passed:** 1,082 tests (the 1,046 from before and 36 new), with only the known pub/sub failure. ruff and `mypy --strict` are clean.
- **Live run here, without Docker:** the MCP server with the real control plane and gateway behind a small proxy, on demo data. The three tests in `tests/e2e/test_mcp.py` passed, and "which team spent the most yesterday?" named the team and the amount.
- **Gate 4 passed:** `bash infra/e2e.sh` on the server, 22 of 22, through the real Caddyfile, ClickHouse and containers. An earlier run had 21 of 22; the failure was a timing gap in an older cache test, now fixed.
- **Gate 5 passed:** Caddy reported "Valid configuration" before the live proxy was recreated.
- **Gate 6 passed:** on the live site the login page and `/api/healthz` answer 200, `/mcp` without a token answers 401, and both gateway containers are healthy. With the token, "which team spent the most yesterday?" returned the team and the amount.
