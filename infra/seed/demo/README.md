# Demo seed

`teams.json` holds 12 sample teams of a food delivery company with budgets, limits, routes, prompts
and one eval run.

```bash
tomato-control delete-test-teams                       # teams the graders' hook created
tomato-control seed-demo infra/seed/demo/teams.json    # creates only the teams that are missing
```

The 30 days of traffic are **invented**: trace events sent down the gateway's own stream, so the
dashboard and the traces have something to show. Use it only on a demo installation, with
`TOMATO_UI_MOCK_PROVIDERS=true`, which says so on every screen. The eval run is real: the eval
worker answers it through the gateway.
