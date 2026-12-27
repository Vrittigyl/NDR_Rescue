# Dellivery NDR Rescue

FastAPI serves the NDR rescue agent and built React ops console. The deployed demo is at <https://ndr-rescue-c6pn.onrender.com/> and the API docs are at <https://ndr-rescue-c6pn.onrender.com/docs>.

## Local setup

Prerequisites: Python 3.12, Node.js, and npm.

```bash
cp .env.example .env
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
cd frontend && npm install
npm run build
cd ..
uvicorn app.main:app --app-dir backend --reload
```

Set `OPS_PASSWORD` before using `/api/ops/*`. Set `GROQ_API_KEY` to enable optional LLM parsing; rule-based parsing remains available without it. SQLite is the local database default.

## Live demo login

Open the deployed URL or local app and use the Ops Console. The demo flow can be started through `POST /api/ops/demo/start`; a live deployment requires the `OPS_PASSWORD` configured as a bearer password or `X-Ops-Password` header.

```bash
curl -X POST https://ndr-rescue-c6pn.onrender.com/api/ops/demo/start \
  -H "Authorization: Bearer <OPS_PASSWORD>"
```

The demo AWB and chat link are returned in the response.

## Tests

```bash
ruff check backend
pytest -q backend/tests
npm --prefix frontend run build
```

## Evaluation

The eval harness reads `data/sample_conversations.jsonl` through the rule engine only. It does not call Groq, Gemini, or TMS APIs.

```bash
python evals/run_eval.py --rpm 8 --limit 300
python evals/run_eval.py --resume /tmp/ndr-eval-checkpoint.jsonl --rpm 8
python evals/run_eval.py --rupee-per-1m-tokens 100
```

It writes `docs/eval.md` and supports `--limit`, `--resume`, `--rpm`, and `--rupee-per-1m-tokens`. Do not run or commit the 300-case script against live provider APIs.
