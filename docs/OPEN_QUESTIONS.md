# Open questions

What is still open, and how the earlier questions were settled. Updated on 2026-12-27, after the platform went live. The numbers stay the same because other documents refer to them.

## Still open

| # | Question | What is known today | Next step |
|---|---|---|---|
| 8 | A second real provider with credit | Gemini answers on the live gateway, and the refund agent handled 7 of 7 cases with it. The Anthropic key is set, but its account has no credit yet, so a live request fails while Gemini is down. Fallback itself is covered by the tests with fake providers | Add credit, then send `X-Tomato-Chaos: fail-provider=gemini` |
| 8 | Eval results from real models | The pipeline, scoring, report and promote work. The numbers come from fake providers and prove the plumbing, not the quality of a model | Run the `refund-decision` eval: v1 and v2 on two real models, about 120 small calls |
| 9 | "Promote a prompt within 1 second" | Promoting needs no deploy. The time until every running gateway serves the new version was never measured with real Redis | Promote on the live stack and time both gateways |
| 11 | Embedding similarity in evals and in the shadow report | The embedding server is live and serves the semantic cache. The shadow report compares by text overlap | Use the same server for both |
| 12 | Security scans | `pip-audit`, Trivy and gitleaks have not been run. A pattern search of the git history found no provider key | Run them before any real use |
| 3 | Public-key endpoint (JWKS) | Not required by the brief. The gateway reads the public key from its settings | Build it when keys must rotate without a restart |

## Settled

| # | Question | Answer |
|---|---|---|
| 1 | Gemini was listed but had no key | The live gateway has a Gemini key and prefers Gemini when a request names no model |
| 2 | Postman collection of the contract | Built: [tomato.postman_collection.json](../tools/postman/tomato.postman_collection.json), 14 requests with checks. On the live site 24 of 26 checks pass; the other two are the "Gemini is down" request, which needs item 8 |
| 4 | Meaning match in the response cache | Built. Similarity alone is unsafe, so the question's telling words must match first ([ADR-0006](adr/0006-telling-words-gate-the-meaning-match.md), [M4_PLAN.md](M4_PLAN.md) §8) |
| 5 | How to test the meaning match without Docker | With the real model in a throwaway environment. Checked again on the live site |
| 6 | End-to-end tests on the full Docker stack | 22 of 22 passed on the server (`bash infra/e2e.sh`), with fake providers and real Redis 8, ClickHouse and embeddings. This run was before the last provider changes, which the unit and integration tests cover |
| 7 | Blocked topics by meaning (M5b) | Measured and left out: it refused 4 of 40 normal questions ([M5_PLAN.md](M5_PLAN.md)). A team can add related words to its list |
| 9 | A real Redis 8 | Two run on the server. Load test there: p95 35 ms of gateway overhead at 50 streams |
| 10 | A ClickHouse server for the live demo | Runs on the server and feeds the live dashboard and traces |
| 11 | The embedding server | Runs on the server (`multilingual-e5-small`, served by TEI) |
| 12 | Where the platform is deployed | <https://tomato.179.198.193.246.sslip.io>, on one Linux server with Docker Compose and TLS |

Features left out on purpose are in the [README](../README.md#known-limitations) and the [guide](GUIDE.md#known-limitations).
