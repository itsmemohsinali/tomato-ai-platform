# Refund agent seed

- `setup.py`: creates the agent's team, route and prompt; run by `infra/start-agent.sh`.
- `refund-agent.v1.json`: the `refund-agent` prompt, as the body for
  `POST /api/v1/prompts/{id}/versions`. Label it `production`; the agent sends
  `X-Tomato-Prompt: refund-agent@production` and the customer's name as `customer_name`.
- Demo customers and orders: `tomato-refund-agent seed` (idempotent). The paths of the demo live
  on two customers:

| Order | Customer | What happens |
|---|---|---|
| TMT-2001 | CUST-01 | delivered 75 min late, 3 h ago: refund approved |
| TMT-2002 | CUST-01 | delivered 60 h ago: denied, past the 48-hour window |
| TMT-2003 | CUST-01 | ₹2,440 order: above ₹1,000, escalated to a person |
| TMT-2004 | CUST-02 | already refunded in full: denied |
| TMT-2005 | CUST-02 | ₹300 of ₹580 refunded earlier: at most ₹280 more |
| TMT-2006 | CUST-02 | missing item, 2 h ago: refund approved |
| TMT-2007 | CUST-02 | still out for delivery: denied |

On the mock providers a scripted brain drives the tools (it reads the order id, the reason words
and any ₹ amount from the customer's message). With real Gemini (3.5 Flash-Lite, 2026-12-27), all
these paths except TMT-2005 were tried, plus another customer's order: 7 of 7 ended as listed.
