# Discovery Note: Dellivery NDR Rescue Pilot

## 1. Problem & Context
- Roughly **18%** of Dellivery's COD shipments fail on the first attempt (NDR), and every Return-to-Origin (RTO) costs D2C brands **₹150–₹200** in two-way freight.
- **Current process:** A **40-person NDR desk in Gurugram** calls customers manually from a spreadsheet, reaching only **~35%** of them—often after the courier has already marked the shipment for RTO.
- **Business risk:** Brands are churning over high RTO rates.

## 2. Users & Stakeholders
- **End Customers:** COD recipients replying in English, Hinglish (Roman script), Hindi (Devanagari), or Tamil.
- **NDR Desk Agents (Gurugram, led by Fatima):** Need a live console to monitor chats, handle edge cases (unresponsive or ambiguous customers), and take over conversations manually.
- **Last-Mile Ops Leadership (Ritu Malhotra):** Needs rescue metrics, RTO impact, and unit cost per rescued shipment (**target: ≤ ₹10/shipment**).
- **TMS Engineering (Karan):** Owns the legacy TMS API and enforces rate limits, idempotency, and pincode/opt-out endpoints.

## 3. Success Metrics (4-Week Pilot Targets)
| Metric | Formula | Baseline | Target |
| :--- | :--- | :---: | :---: |
| **RTO Rate** | `(RTO shipments / Total failed NDRs) × 100` | 31% | **< 24%** |
| **Re-attempt Success** | `(Delivered on re-attempt / Total rescheduled) × 100` | — | **> 70%** |
| **Median Time to Resolve** | Median `(timestamp_written - timestamp_ndr_created)` | Manual / late | **< 2 hours** (reach in < 30 min) |
| **Cost per Rescued Shipment** | `Total LLM + infra cost / Rescued shipments` | Manual desk | **≤ ₹10** |

## 4. Scope vs. Non-Scope
### In Scope (5-Day Build)
- Polling the TMS NDR feed (paginated, 50/page) with deduping, rate limiting (**30 req/min per API key**), and retries with backoff.
- Idempotent write-backs using the `Idempotency-Key` header + local intent tracking and read-before-retry on unclear failures.
- Multilingual WhatsApp-style web chat (English, Hinglish, Hindi script, Tamil) handling:
  - **Reschedule:** Today to +3 days, excluding Sundays, slots: *morning, afternoon, evening*.
  - **Address Correction:** House number, landmark, and pincode validation via the TMS pincode endpoint before writing.
  - **COD → Prepaid:** Trigger TMS payment link (clearly labelled demo step, no discounts).
  - **Refusal / "Not ordered":** Confirm once; mark RTO if they insist.
  - **Abuse / Opt-out:** Polite close on abuse; immediate `STOP` opt-out calling the TMS opt-out endpoint permanently.
  - **Silence:** Exactly **1 reminder**, then hand off to the ops desk.
- PII masking (phone numbers, addresses, names, emails) before any LLM call or log line.
- Ops console with live list, filters, full shipment timeline, human takeover/hand-back, and rescue metrics.

### Out of Scope (Non-Scope)
- Production Meta WhatsApp Business API approval / templates.
- Real payment gateway checkout (handled by TMS payment link).
- Relying on TMS webhooks (dropped events noted by Karan; polling is the primary ingestion path).
- Outbound voice calls and multi-brand billing workflows.

## 5. Key Risks & Mitigations
- **Double-booking re-attempts (courier penalty):** Send `Idempotency-Key` on every write, persist a unique `write_intents` row in DB, and `GET` shipment state before retrying any timeout/500.
- **TMS instability (random 500s, 30 req/min limit):** Async client with per-key token bucket rate limiter (headroom below 30 rpm) and exponential backoff with jitter.
- **Legal / PII exposure:** Regex/entity PII masker strips phones, names, emails, and addresses before LLM calls and logs.
- **Unauthorized promises (discounts/refunds):** LLM returns *structured JSON only*; all customer-facing text comes from reviewed templates.
- **Unserviceable pincodes:** Validate corrected pincodes against the TMS pincode endpoint before writing address updates.
- **Spam / compliance violation:** Enforce a hard cap of 1 reminder and persist `STOP` opt-outs immediately in both the local DB and TMS opt-out endpoint.

**Eval Hook & TMS Credentials:** The /api/eval/* endpoints keep each conversation's TMSClient strictly in memory and never persist the caller's tms_api_key to SQLite (zero credentials at rest). Write idempotency under dropped or 5xx TMS responses is handled in-request via Idempotency-Key headers and read-after-write verification (get_shipment).
**Limitation:** Because _clients is in memory, restarting the backend mid-conversation returns 404 Conversation not found for existing eval IDs. In production, the deployment runs without --reload, and for local dev restarts, simply start a new eval conversation.