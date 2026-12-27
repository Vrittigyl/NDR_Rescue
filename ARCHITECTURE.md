# Architecture

```mermaid
flowchart LR
  NDR[NDR event] --> P[Polling/API]
  P --> C[Conversation + timeline]
  C --> E[ConversationEngine]
  E --> M[PII masking + rules/LLM JSON]
  M --> R[Reviewed reply template]
  R --> U[Customer chat]
  E --> T[Idempotent TMS write]
  T --> O[Ops console]
```

## TMS idempotency

TMS writes use a stable intent and idempotency key. Before retrying an unclear write, the engine reads shipment state; the timeline records the action and outcome. The write path uses the documented TMS endpoints only.

## PII masking

Customer text is masked before every LLM call and masked through the root logging filter before log emission. API keys, phone numbers, addresses, and raw messages are not printed or stored in log fields.

## Trade-offs

- SQLite locally and Postgres in production share SQLAlchemy `create_all()` startup behavior.
- Rule parsing is deterministic and works without a provider; optional LLM parsing accepts structured JSON only.
- The reminder is persisted and sent once; customer replies cancel any pending reminder.
- STOP is persisted per AWB and checked before every restored agent turn.

## Known limits

- WhatsApp/Twilio channel delivery is not implemented; the web chat demo represents the channel.
- Real payment collection is not taken in-app.
- The eval harness measures the rule engine and deliberately does not call external APIs.
