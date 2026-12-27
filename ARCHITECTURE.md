# Architecture — Dellivery NDR Rescue

A hybrid rule-and-LLM failed-delivery rescue platform built with **FastAPI**, **React + TypeScript (Vite)**, **SQLAlchemy** (SQLite locally, Render PostgreSQL in production), **Groq (`LLMAdapter`)**, and an async **Dellivery TMS Sandbox** client.

---

## System Diagram

```mermaid
flowchart LR
  subgraph Input["Ingestion & Channels"]
    NDR["TMS NDR Events (/v1/ndr)"]
    CHAT["WhatsApp-style Web Chat (/chat/{token})"]
    EVAL["Eval API (/api/eval)"]
  end

  subgraph Core["FastAPI Backend"]
    TMS["TMSClient\n(rate limiter · backoff · pagination)"]
    ENG["ConversationEngine\n(state machine · templates)"]
    MASK["PII Masking\n(pre-LLM + root log filter)"]
    PARSE["Hybrid Intent Parser\n(Rules first → Groq JSON fallback)"]
    OPS["Ops API (/api/ops)\n(takeover · filters · metrics)"]
  end

  subgraph Data["Persistence"]
    DB[("SQLite (local)\nPostgreSQL (Render)")]
  end

  subgraph UI["Frontend (React + Vite)"]
    CONSOLE["Ops Console\n(live inbox · timeline · demo launcher)"]
  end

  NDR --> TMS
  CHAT --> ENG
  EVAL --> ENG
  TMS <--> ENG
  ENG --> MASK --> PARSE --> ENG
  ENG <--> DB
  OPS <--> DB
  OPS <--> CONSOLE
  CHAT -. "polls /api/chat/{token}" .-> DB
```

**Request lifecycle:**
1. An NDR event opens a `Conversation` seeded with the failure reason (`ADDRESS_ISSUE`, `CUSTOMER_REFUSED`, `COD_NOT_READY`, `unreachable`) and preferred language (`en`, `hinglish`, `hi`, `ta`, `ta_latn`).
2. Incoming customer text is committed to `messages` **before** running `ConversationEngine.process()`, ensuring failed TMS writes never drop a customer turn.
3. Text is PII-masked and parsed deterministically via rules; ambiguous or multi-slot messages fall back to Groq returning strict JSON.
4. Once confirmed, `TMSClient` executes an idempotent write-back (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) and logs an audit entry in `timeline_events`.
5. Operators monitor everything live in the Ops Console and can pause automation via Human Takeover / Hand Back.

---

## Data Model

8 SQLAlchemy tables backing both SQLite (local) and PostgreSQL (production on Render):

| Table | Role | Key Fields / Notes |
| --- | --- | --- |
| `conversations` | Core state machine | `id`, `awb`, `state`, `language`, `pending_action`, `pending` (JSON with ISO date/slot), `ambiguous_count`, `reminder_due_at`, `reminder_sent` |
| `conversation_meta` | Operational metadata | Chat token (`/chat/{token}`), brand, failure reason, human takeover flag |
| `messages` | Full transcript | `conversation_id`, `role` (`customer` \| `assistant` \| `human`), `content`, `created_at` |
| `ndr_events` | Cached NDR payloads | Failure `reason_code`, customer preferred language, AWB snapshot |
| `shipments` | Cached shipment state | Delivery status, address, payment mode, `next_attempt` |
| `timeline_events` | Audit trail | `event_type`, structured `details`, `created_at` (rendered in Ops Console timeline) |
| `opt_outs` | Compliance / `STOP` registry | Per-AWB opt-out state checked before every agent turn |
| `write_intents` | Idempotent write ledger | Tracks pending/confirmed TMS writes so retries reuse the same `Idempotency-Key` |

---

## Core Engineering Decisions & Guarantees

### 1. TMS Idempotency & Fault Tolerance
* **Sliding-window rate limiter:** Caps outbound traffic at **25 req/60s per API key** (under the 30 req/min sandbox limit) using a SHA-256 keyed async lock.
* **Exponential backoff & retries:** Retries `429` (honoring `Retry-After`), `5xx`, and `httpx.TransportError` up to 5 attempts.
* **Read-after-write verification:** On ambiguous failures (`5xx` or dropped connection), `TMSClient._write()` calls `get_shipment(awb)` and checks an action-specific predicate (`applied(shipment)`). If it didn't land, it raises `TMSWriteUncertain` so the customer can reply `yes` to retry safely with the **same `Idempotency-Key`**.
* **Validation before writes:** Enforces IST date window (today to +3 days, excluding Sundays), valid slots (`morning`/`afternoon`/`evening`), and pincode serviceability (`check_pincode`) before hitting write endpoints.

### 2. Safety & PII Masking
* **Pre-LLM & log sanitization:** Customer text is masked before every LLM call. `httpx` and `httpcore` loggers are locked to `WARNING` so AWBs, pincodes, and Bearer API keys never appear in logs.
* **Policy guardrails:** Reviewed reply templates prevent false promises (no refunds/discounts).
* **Immediate `STOP` handling:** Opt-outs are persisted per AWB and synced to `/v1/shipments/{awb}/opt-out`.

### 3. Hybrid Rule + LLM Architecture
* **Deterministic first:** Fast, zero-cost regex/state-machine rules handle clear intents (`reschedule`, `STOP`, `yes`/`no`, dates/slots).
* **Structured LLM fallback:** Groq (`LLMAdapter`) is invoked only when rules are insufficient and must return validated JSON. If `GROQ_API_KEY` is unset or rate-limited, the agent degrades gracefully to rule-based parsing.
* **Evaluation results:** **292/300 (97.3%)** overall accuracy across `en`, `hinglish`, `hi`, and `ta` at a projected paid-tier cost of **₹0.04 per rescued shipment** (see [`docs/eval.md`](docs/eval.md)).

---

## Trade-offs

| Decision | Why We Chose It | Trade-off |
| --- | --- | --- |
| **Hybrid rules + Groq JSON fallback** | Low latency, deterministic edge cases, and ~₹0.04/rescue cost while surviving free-tier rate limits. | Rules need careful maintenance for edge phrasings (e.g., 8 `close_politely` vs `redirect` confusions in eval). |
| **Reviewed reply templates over free-form LLM generation** | Guarantees brand tone, correct Hindi/Tamil script, and zero hallucinated refund/discount promises. | Less conversational variety than open-ended generation. |
| **SQLAlchemy `create_all()` (SQLite + Postgres)** | Fast hackathon iteration with one codebase across local and Render PostgreSQL. | Schema changes on existing prod tables require manual `ALTER TABLE` (no Alembic migrations yet). |
| **Commit customer message before `engine.process()`** | Prevents losing customer turns if a TMS write-back fails and triggers `db.rollback()`. | Adds one extra lightweight DB commit per incoming turn. |
| **Web chat polling (`/chat/{token}`)** | Simple, zero-infra demo that works reliably on Render's free tier without WebSockets. | Slight polling delay (3s) compared to real-time push or Twilio WhatsApp webhooks. |

---

## Known Limits & Next Steps for Production
* **Regex-based address extraction:** Handles structured test patterns cleanly (55/55 in eval), but unstructured, multi-line Indian addresses in the wild would benefit from richer LLM slot-filling and geocoding normalization before hitting check_pincode.
* **Channel & Payments:** Web chat stands in for WhatsApp Business/Twilio webhooks; prepaid conversion updates the TMS mode flag without an in-app payment gateway.
* **Schema Migrations:** Move from `create_all()` to **Alembic** for zero-downtime Postgres migrations.
* **Voice Escalation:** Outbound voice calls for non-responders (`no_reply`) are out of scope for this build.
* **Observability:** Add structured JSON logging with request/AWB correlation IDs and automated alerts on `TMSWriteUncertain` spikes.
