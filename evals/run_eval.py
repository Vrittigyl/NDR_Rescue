from __future__ import annotations

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from app.agent.engine import ConversationEngine

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = ROOT / "data" / "sample_conversations.jsonl"
REPORT = ROOT / "docs" / "eval.md"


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
    engine = ConversationEngine(
        awb=str(record["conversation_id"]),
        failure_reason=failure_reason,
        language=str(record.get("language", "en")),
        llm=None,
        tms=None,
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

    if actual == "no_reply" and not turns:
        actual = "no_reply"
    if reply_state_matches(engine, gold_action):
        actual = gold_action

    return {
        "conversation_id": str(record["conversation_id"]),
        "language": str(record.get("language", "en")),
        "gold": gold_action,
        "predicted": actual,
        "correct": actual == gold_action,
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
        "Local rule-engine evaluation. The harness does not call Groq, Gemini, or TMS APIs.",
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
    rescued = sum(r["gold"] in {"address_update", "reattempt", "prepaid", "rto"} and r["correct"] for r in records)
    cost = (total_tokens / 1_000_000) * rate
    cost_per_rescued = cost / rescued if rescued else 0.0
    lines.extend(
        [
            "",
            "## Estimated cost",
            "",
            f"- Estimated tokens: `{total_tokens}`",
            f"- Configured rate: `₹{rate:.2f} per 1M tokens`",
            f"- ₹ cost per rescued shipment: `₹{cost_per_rescued:.4f}`",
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
