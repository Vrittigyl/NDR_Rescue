# Dellivery NDR Rescue

An AI-powered failed-delivery (NDR) rescue agent and operations console built with FastAPI, React, TypeScript, and Vite. It conducts multilingual WhatsApp-style customer conversations to resolve failed deliveries, syncs confirmed actions back to the Dellivery TMS sandbox with idempotency and retries, and provides a live Ops Console with human takeover.

* **Live Deployment:** <https://ndr-rescue-c6pn.onrender.com/>
* **API Docs (Swagger):** <https://ndr-rescue-c6pn.onrender.com/docs>
* **Repository:** <https://github.com/Vrittigyl/NDR_Rescue>

---

## Local Setup

**Prerequisites:** Python 3.12, Node.js, and npm.

```bash
cp .env.example .env
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

cd frontend && npm install && npm run build && cd ..

uvicorn app.main:app --app-dir backend --reload
```

SQLite is the default local database. Set `OPS_PASSWORD` before using `/api/ops/*`. Set `GROQ_API_KEY` for hybrid LLM parsing; rule-based parsing runs automatically when unset or rate-limited.

---

## Production Database

Local development uses SQLite, while production on Render runs on **PostgreSQL**.

* **Tables :** `conversations`, `conversation_meta`, `messages`, `ndr_events`, `shipments`, `timeline_events`, `opt_outs`, `write_intents`

---

## Environment Variables (`.env.example`)

```env
OPS_PASSWORD=helloworld
DATABASE_URL=sqlite:///./ndr_rescue.db
TMS_BASE_URL=[https://d2fx6o52qv8n2b.cloudfront.net](https://d2fx6o52qv8n2b.cloudfront.net)
TMS_API_KEY=your_tms_api_key
GROQ_API_KEY=your_groq_api_key
REMINDER_DELAY_MINUTES=30
```

| Variable | Description |
| --- | --- |
| `OPS_PASSWORD` | Password for Ops Console login and `/api/ops/*` (`Bearer` token or `X-Ops-Password` header). |
| `DATABASE_URL` | SQLite locally; Render PostgreSQL (`postgresql+psycopg://...`) in production. |
| `TMS_BASE_URL` | Base URL for the Dellivery TMS sandbox API. |
| `TMS_API_KEY` | API key for authenticating TMS reads and idempotent write-backs. |
| `GROQ_API_KEY` | Optional Groq API key for LLM intent parsing (falls back to rules if unset). |
| `REMINDER_DELAY_MINUTES` | Delay before an unanswered conversation is flagged for a reminder. |

---

## Test Logins & Demo Access

* **Ops Console:** <https://ndr-rescue-c6pn.onrender.com/>
* **Demo Password:** `helloworld` 

```bash
curl -X POST [https://ndr-rescue-c6pn.onrender.com/api/ops/demo/start](https://ndr-rescue-c6pn.onrender.com/api/ops/demo/start) \
  -H "Authorization: Bearer helloworld"
```

Returns the demo AWB and tokenized customer chat link (`/chat/{token}`).

---

## Feature Status

### Mandatory

| ID | Requirement | Status | Summary |
| --- | --- | --- | --- |
| **M1** | Discovery note | ✅ Complete | `docs/discovery.md` covering users, process, RTO/re-attempt metrics, scope, and risks. |
| **M2** | TMS integration | ✅ Complete | Rate-limited async client (25 req/60s), exponential backoff, pagination, and idempotent write-backs. |
| **M3** | Conversation agent | ✅ Complete | Reason-specific openings, multilingual replies, structured outcome collection, confirmation, single reminder tracking, and polite closure. |
| **M4** | Write-back & timeline | ✅ Complete | Live TMS updates (`reattempt`, `address`, `payment-mode`, `rto`, `opt-out`) with per-shipment event timelines. |
| **M5** | Ops console | ✅ Complete | Live filtered inbox, chat view, human takeover/handback, and core metrics. |
| **M6** | Safety | ✅ Complete | PII masking in prompts/logs, no refund/discount promises, and `STOP` opt-out synced to TMS. |

### Good to Have & Bonus

| Requirement | Status | Summary |
| --- | --- | --- |
| **G1** Eval harness & cost tracking | ✅ Complete | Resumable runner (`evals/run_eval.py`) producing `docs/eval.md` with outcome accuracy and ₹ cost/rescue. |
| **G2** Brand config | ✅ Complete | Brand metadata and filtering supported across conversations in the Ops Console. |
| **Bonus** Pincode serviceability | ✅ Complete | Checks `TMSClient.check_pincode()` before accepting address updates. |
| **Bonus** Hindi & Tamil scripts | ✅ Complete | Supports `en`, `hinglish`, `hi` (Devanagari), `ta` (Tamil script), and `ta_latn`. |
| **Bonus** Outbound voice call | ⏳ Not implemented | Out of scope for this build. |

### Additional Features Added

* **One-Click Demo Launcher:** Starts a live conversation from the Ops Console and opens the tokenized customer chat (`/chat/{token}`) in a new tab.
* **Hybrid Rule + LLM Fallback:** Seamlessly falls back to deterministic rules when `GROQ_API_KEY` is unset or rate-limited.
* **Read-After-Write Recovery:** On `5xx`/dropped writes, verifies shipment state via `get_shipment` before retrying with the same idempotency key.
* **In-UI Cost Transparency:** Displays projected Groq paid-tier cost per rescue (~₹0.04/rescue; ₹0 on free tier) with metric tooltips.

---

## Tests & Evaluation

```bash
ruff check backend
pytest -q backend/tests
npm --prefix frontend run build
```

Run the evaluation harness (paced for Groq free-tier limits):

```bash
PYTHONPATH=backend:. backend/.venv/bin/python -m evals.run_eval \
  --limit 240 \
  --rpm 8 \
  --resume eval_llm_checkpoint.jsonl
```

Supported flags: `--limit`, `--resume`, `--rpm`, and `--rupee-per-1m-tokens`.

### Results (Groq LLM Fallback + `MockTMS`)

* **Overall Accuracy:** **292/300 (97.3%)** — `hinglish` 100.0% (88/88), `en` 98.9% (93/94), `ta` 95.9% (47/49), `hi` 92.8% (64/69).
* **Estimated Cost:** **₹0.04 per rescued shipment** (`openai/gpt-oss-20b` projected paid-tier rate of ₹26.18/1M tokens, ~17,098 estimated tokens, ₹0.015/call × 2.5 avg calls/rescue).

Full breakdown and confusion matrix: [`docs/eval.md`](docs/eval.md).

---

## AI Usage Log

| Tool | Usage |
| --- | --- |
| **GitHub Copilot** | Scaffolding FastAPI routes, React/TypeScript UI components, and test/eval scripts. |
| **Gemini** | Debugging TMS write-backs (`404` sample AWBs, date comparisons), fixing PostgreSQL schema drift, pacing eval runs, and documentation. |
| **Groq API (Runtime)** | Hybrid LLM intent parsing alongside rule-based heuristics (~₹0.04 projected paid-tier cost per rescue; ₹0 on free tier). |
