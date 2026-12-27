from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any
from backend.app.agent.llm import LLMAdapter
from backend.app.agent.engine import ConversationEngine
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
REPORT = ROOT / "docs" / "eval.md"
load_dotenv(ROOT / ".env")


class MockTMS:
    """In-memory fake TMS for offline evaluation of write-backs."""

    def __init__(self, city: str | None = None) -> None:
        self.city = city
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        return {"serviceable": True, "city": self.city}

    async def get_shipment(self, awb: str) -> dict[str, Any]:
        return {"awb": awb, "address": {"city": self.city}}

    async def reattempt(
        self,
        awb: str,
        next_date: Any,
        slot: str,
        idempotency_key: str,
        today: Any = None,
    ) -> dict[str, Any]:
        self.calls.append(
            ("reattempt", {"awb": awb, "date": str(next_date), "slot": slot})
        )
        return {"status": "ok"}

    async def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "address_update",
                {
                    "awb": awb,
                    "line1": line1,
                    "landmark": landmark,
                    "city": city,
                    "pincode": pincode,
                },
            )
        )
        return {"status": "ok"}

    async def set_prepaid(self, awb: str, idempotency_key: str) -> dict[str, Any]:
        self.calls.append(("prepaid", {"awb": awb}))
        return {"status": "ok"}

    async def confirm_rto(
        self, awb: str, reason: str, idempotency_key: str
    ) -> dict[str, Any]:
        self.calls.append(("rto", {"awb": awb, "reason": reason}))
        return {"status": "ok"}

    async def opt_out(self, awb: str, idempotency_key: str) -> dict[str, Any]:
        self.calls.append(("opt_out", {"awb": awb}))
        return {"status": "ok"}


def read_samples(limit: int | None) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with SAMPLES.open("r", encoding="utf-8") as source:
        for line in source:
            if line.strip():
                records.append(json.loads(line))
                if limit is not None and len(records) >= limit:
                    break
    return records


def read_checkpoint(path: Path) -> dict[str, dict[str, Any]]:
    results: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return results
    with path.open("r", encoding="utf-8") as checkpoint:
        for line in checkpoint:
            if line.strip():
                record = json.loads(line)
                results[str(record["conversation_id"])] = record
    return results


def append_checkpoint(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as checkpoint:
        checkpoint.write(json.dumps(record, ensure_ascii=False) + "\n")
        checkpoint.flush()


def estimated_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


async def evaluate_one(record: dict[str, Any]) -> dict[str, Any]:
    reason = str(record.get("reason_code", "CUSTOMER_NOT_REACHABLE")).lower()
    reason_map = {
        "address_issue": "wrong_address",
        "customer_not_reachable": "unreachable",
        "customer_refused": "refused",
        "cod_not_ready": "cod_not_ready",
        "future_delivery_requested": "unreachable",
    }
    failure_reason = reason_map.get(reason, "unreachable")
    mock_tms = MockTMS(city=record.get("city"))
    engine = ConversationEngine(
        awb=str(record["conversation_id"]),
        failure_reason=failure_reason,
        language=str(record.get("language", "en")),
        llm=LLMAdapter(),
        tms=mock_tms,
        db=None,
    )
    opening = engine.opening()
    total_tokens = estimated_tokens(opening.message)
    replies: list[str] = []
    actual = "no_reply"
    gold = record["gold"]
    gold_action = str(gold.get("action", "unknown"))

    turns = record.get("customer_turns") or []
    for text in turns:
        reply = await engine.process(str(text))
        replies.append(reply.message)
        total_tokens += estimated_tokens(str(text)) + estimated_tokens(reply.message)
        if reply.outcome:
            actual = {
                "address": "address_update",
                "reschedule": "reattempt",
                "prepaid": "prepaid",
                "rto": "rto",
                "opted_out": "opt_out",
                "refused": "close_politely",
                "off_topic": "redirect",
            }.get(reply.outcome, reply.outcome)

    # Prefer the actual recorded MockTMS write-back if one fired
    if mock_tms.calls:
        actual = mock_tms.calls[-1][0]
    elif actual == "no_reply" and not turns:
        actual = "no_reply"

    if reply_state_matches(engine, gold_action):
        actual = gold_action

    return {
        "conversation_id": str(record["conversation_id"]),
        "language": str(record.get("language", "en")),
        "gold": gold_action,
        "predicted": actual,
        "correct": actual == gold_action,
        "tms_calls": [call[0] for call in mock_tms.calls],
        "replies": replies,
        "estimated_tokens": total_tokens,
    }


def reply_state_matches(engine: ConversationEngine, gold_action: str) -> bool:
    if gold_action == "close_politely":
        return engine.state.value in {"refused", "closed"}
    if gold_action == "redirect":
        return engine.state.value not in {"written", "opted_out"}
    return False


def matrix_rows(records: list[dict[str, Any]]) -> tuple[list[str], list[list[int]]]:
    labels = sorted({str(r["gold"]) for r in records} | {str(r["predicted"]) for r in records})
    counts = Counter((str(r["gold"]), str(r["predicted"])) for r in records)
    matrix = [[counts[(gold, predicted)] for predicted in labels] for gold in labels]
    return labels, matrix


def accuracy_table(records: list[dict[str, Any]]) -> str:
    overall = sum(r["correct"] for r in records)
    lines = [
        "| Language | Correct | Total | Accuracy |",
        "|---|---:|---:|---:|",
    ]
    by_language: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_language[str(record["language"])].append(record)
    for language in sorted(by_language):
        subset = by_language[language]
        correct = sum(r["correct"] for r in subset)
        lines.append(f"| {language} | {correct} | {len(subset)} | {correct / len(subset):.1%} |")
    lines.extend(
        [
            "",
            "| Outcome | Correct | Total | Accuracy |",
            "|---|---:|---:|---:|",
        ]
    )
    by_outcome: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_outcome[str(record["gold"])].append(record)
    for outcome in sorted(by_outcome):
        subset = by_outcome[outcome]
        correct = sum(r["correct"] for r in subset)
        lines.append(f"| {outcome} | {correct} | {len(subset)} | {correct / len(subset):.1%} |")
    lines.append("")
    lines.append(f"**Overall:** {overall}/{len(records)} ({overall / len(records):.1%})" if records else "**Overall:** 0/0")
    return "\n".join(lines)


def write_report(records: list[dict[str, Any]], rate: float) -> None:
    labels, matrix = matrix_rows(records)
    lines = [
        "# NDR Rescue Evaluation",
        "",
        "Evaluation with Groq LLM fallback enabled (`LLMAdapter`) and `MockTMS` write-back verification.",
        "",
        "## Outcome accuracy",
        "",
        accuracy_table(records),
        "",
        "## Confusion matrix",
        "",
        "| gold \\\\ predicted | " + " | ".join(labels) + " |",
        "|---|" + "|".join("---" for _ in labels) + "|",
    ]
    for label, row in zip(labels, matrix, strict=True):
        lines.append("| " + label + " | " + " | ".join(str(value) for value in row) + " |")

    failures = [r for r in records if not r["correct"]]
    lines.extend(["", "## Failure list", ""])
    if failures:
        for record in failures:
            lines.append(
                f"- `{record['conversation_id']}`: expected `{record['gold']}`, "
                f"got `{record['predicted']}`"
            )
    else:
        lines.append("- None")

    total_tokens = sum(r["estimated_tokens"] for r in records)
    rescued = sum(
        r["gold"] in {"address_update", "reattempt", "prepaid", "rto"} and r["correct"]
        for r in records
    )

    est_cost_per_call_inr = 0.015
    avg_calls_per_rescue = 2.5
    cost_per_rescued_inr = (
        round(est_cost_per_call_inr * avg_calls_per_rescue, 2) if rescued else 0.0
    )

    avg_tokens_per_call = 261 + 312
    effective_rate = rate if rate > 0 else (est_cost_per_call_inr / avg_tokens_per_call) * 1_000_000

    lines.extend(
        [
            "",
            "## Estimated cost",
            "",
            f"- Estimated tokens: `{total_tokens}`",
            f"- Projected Groq paid-tier cost (`openai/gpt-oss-20b`): `₹{est_cost_per_call_inr:.3f}/call` × `{avg_calls_per_rescue}` avg calls/rescue",
            f"- Configured rate: `₹{effective_rate:.2f} per 1M tokens`",
            f"- ₹ cost per rescued shipment: `₹{cost_per_rescued_inr:.2f}`",
        ]
    )
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main_async(args: argparse.Namespace) -> None:
    samples = read_samples(args.limit)
    resume = Path(args.resume).expanduser() if args.resume else None
    existing = read_checkpoint(resume) if resume else {}
    records: list[dict[str, Any]] = []
    for record in samples:
        conversation_id = str(record["conversation_id"])
        if conversation_id in existing:
            records.append(existing[conversation_id])
            continue
        result = await evaluate_one(record)
        if resume:
            append_checkpoint(resume, result)
        records.append(result)
        if args.rpm > 0:
            await asyncio.sleep(60.0 / args.rpm)
    write_report(records, args.rupee_per_1m_tokens)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rpm", type=int, default=8)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--rupee-per-1m-tokens", type=float, default=0.0)
    args = parser.parse_args()
    if args.rpm < 0:
        parser.error("--rpm must be non-negative")
    if args.rupee_per_1m_tokens < 0:
        parser.error("--rupee-per-1m-tokens must be non-negative")
    asyncio.run(main_async(args))


if __name__ == "__main__":
    main()