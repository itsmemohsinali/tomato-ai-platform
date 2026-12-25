# Eval seed: refund decisions

- `refund-decision.v1.json`, `refund-decision.v2.json`: two versions of the `refund-decision`
  prompt, as bodies for `POST /api/v1/prompts/{id}/versions`. Version 2 adds the 48-hour refund
  window and the ₹1,000 escalation rule to the system message; nothing else changes.
- `refund-cases.jsonl`: 30 cases for `POST /api/v1/teams/{id}/datasets?name=refund-cases`.
  Each expected answer follows the full policy (both rules). Tags: `late`, `missing`, `wrong`,
  `quality`, `already`, `partial`, `expired`, `high`.
- Scorer for a run: `{"type": "json_fields_match", "fields": ["decision", "amount_inr"]}`.

On the mock providers, version 2 scores higher only because its text states more of the policy
(the mock applies the rules its system message states). Real accuracy needs real models.
