# Week 1 Rollout Measurements

## Daily dashboard

| Metric | Definition | Guardrail |
|---|---|---|
| Rescue rate | Rescued deliveries / contacted NDR shipments | Review by language and reason |
| RTO prevented | Saved re-attempt/address/prepaid outcomes | Reconcile against TMS |
| Median response | Opening to first customer reply | Under 30 minutes |
| Opt-out compliance | STOP conversations receiving zero later agent messages | 100% |
| Reminder compliance | One reminder maximum per conversation | 100% |
| Human handoff | Handoffs / ambiguous or abuse contacts | Track unresolved queue age |
| Cost | LLM and channel cost / rescued shipment | Report with ₹ 1M-token assumptions |

## Measurement plan

1. Use explicit AWB and conversation IDs, but redact customer identifiers in exports.
2. Verify TMS timeline state, not chat state, as the write outcome source.
3. Segment rescue and failure rates by language, reason, brand, and hour.
4. Review a random sample of 20 conversations daily, including opt-outs and handoffs.
5. Reconcile RTO, re-attempt, address, and prepaid outcomes with courier records.
6. Stop rollout if opt-out leaks, wrong writes, or PII log exposure are observed.
