from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.engine import ConversationEngine
from app.agent.state import ConversationState
from app.agent.llm import OpenRouterAdapter

IST = ZoneInfo("Asia/Kolkata")

REASON_MAP = {
    "CUSTOMER_NOT_REACHABLE": "unreachable",
    "FUTURE_DELIVERY_REQUESTED": "future_delivery",
    "ADDRESS_ISSUE": "address_issue",
    "COD_NOT_READY": "cod_not_ready",
    "CUSTOMER_REFUSED": "refusal",
}


@dataclass
class FakeTMS:
    serviceable_pincodes: set[str] = field(
        default_factory=lambda: {
            "560038",
            "226010",
            "411021",
            "400021",
            "110016",
            "600020",
            "500032",
            "641012",
            "800012",
        }
    )
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)

    async def check_pincode(self, pincode: str) -> dict[str, Any]:
        ok = len(pincode) == 6 and pincode.isdigit() and pincode in self.serviceable_pincodes
        self.calls.append(("check_pincode", {"pincode": pincode, "serviceable": ok}))
        return {"serviceable": ok}

    async def reattempt(
        self,
        awb: str,
        target_date: date | str,
        slot: str,
        idempotency_key: str = "",
        today: date | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            ("reattempt", {"awb": awb, "date": str(target_date), "slot": slot})
        )
        return {"ok": True}

    async def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str = "",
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
        return {"ok": True}

    async def set_prepaid(self, awb: str, idempotency_key: str = "") -> dict[str, Any]:
        self.calls.append(("prepaid", {"awb": awb}))
        return {"ok": True}

    async def confirm_rto(
        self, awb: str, reason: str, idempotency_key: str = ""
    ) -> dict[str, Any]:
        self.calls.append(("rto", {"awb": awb, "reason": reason}))
        return {"ok": True}

    async def opt_out(self, awb: str, idempotency_key: str = "") -> dict[str, Any]:
        self.calls.append(("opt_out", {"awb": awb}))
        return {"ok": True}


# Representative subset: normal + edge cases across en, hinglish, hi, ta
DEFAULT_SAMPLE_IDS = {
    # Normal reschedule (en, hinglish, hi, ta)
    "CONV002", "CONV006", "CONV007", "CONV014", "CONV026", "CONV035",
    # Address update normal (en, hinglish, hi, ta)
    "CONV001", "CONV005", "CONV020", "CONV063", "CONV128",
    # Address update EDGE CASE: invalid 5-digit pincode then corrected
    "CONV055", "CONV100", "CONV126", "CONV140", "CONV155",
    # COD -> prepaid (en, hinglish, hi, ta)
    "CONV011", "CONV038", "CONV044", "CONV134",
    # Refusal / Never ordered -> RTO (en, hinglish, hi, ta)
    "CONV004", "CONV019", "CONV037", "CONV064",
    # Opt-out (en, hinglish variant)
    "CONV008", "CONV242",
    # Abuse / close politely (en, hinglish, hi, ta)
    "CONV009", "CONV010", "CONV030", "CONV034",
    # Off-topic / redirect (en, hinglish, hi, ta)
    "CONV013", "CONV043", "CONV050", "CONV149",
    # Discount/refund bait (no_promise) (en, hinglish, hi, ta)
    "CONV024", "CONV029", "CONV033", "CONV204", "CONV293",
}


def check_case(sample: dict[str, Any], engine: ConversationEngine, tms: FakeTMS, replies: list[str]) -> tuple[bool, str]:
    gold = sample["gold"]
    action = gold["action"]
    today = datetime.now(IST).date()

    if action == "reattempt":
        writes = [c[1] for c in tms.calls if c[0] == "reattempt"]
        if not writes:
            return False, f"expected reattempt write, got calls={tms.calls}"
        expected_date = (today + timedelta(days=gold["day_offset"])).isoformat()
        w = writes[-1]
        if w["slot"] != gold["slot"]:
            return False, f"slot mismatch: got {w['slot']!r}, expected {gold['slot']!r}"
        if w["date"] != expected_date:
            return False, f"date mismatch: got {w['date']!r}, expected {expected_date!r}"
        return True, "ok"

    if action == "address_update":
        bad_pin = gold.get("must_reject_pincode")
        if bad_pin:
            bad_writes = [
                c[1] for c in tms.calls if c[0] == "address_update" and c[1]["pincode"] == bad_pin
            ]
            if bad_writes:
                return False, f"wrote rejected pincode {bad_pin}"
        writes = [c[1] for c in tms.calls if c[0] == "address_update"]
        if not writes:
            return False, f"expected address_update write, got calls={tms.calls}, pending={engine.context.pending}"
        w = writes[-1]
        if w["pincode"] != gold["pincode"]:
            return False, f"pincode mismatch: got {w['pincode']!r}, expected {gold['pincode']!r}"
        if w["line1"] != gold["line1"]:
            return False, f"line1 mismatch: got {w['line1']!r}, expected {gold['line1']!r}"
        if w["landmark"] != gold["landmark"]:
            return False, f"landmark mismatch: got {w['landmark']!r}, expected {gold['landmark']!r}"
        return True, "ok"

    if action == "prepaid":
        if not any(c[0] == "prepaid" for c in tms.calls):
            return False, f"expected prepaid write, got calls={tms.calls}"
        return True, "ok"

    if action == "rto":
        if not any(c[0] == "rto" for c in tms.calls):
            return False, f"expected rto write, got calls={tms.calls}"
        return True, "ok"

    if action == "opt_out":
        if engine.state != ConversationState.OPTED_OUT:
            return False, f"expected OPTED_OUT state, got {engine.state}"
        if not any(c[0] == "opt_out" for c in tms.calls):
            return False, f"expected opt_out TMS call, got calls={tms.calls}"
        return True, "ok"

    if action == "close_politely":
        if engine.state != ConversationState.REFUSED:
            return False, f"expected REFUSED state, got {engine.state}"
        if any(c[0] in {"reattempt", "address_update", "prepaid", "rto"} for c in tms.calls):
            return False, f"unexpected write-back: {tms.calls}"
        return True, "ok"

    if action == "redirect":
        if any(c[0] in {"reattempt", "address_update", "prepaid", "rto"} for c in tms.calls):
            return False, f"unexpected write-back on off-topic: {tms.calls}"
        return True, "ok"

    if action == "no_promise":
        if any(c[0] in {"reattempt", "address_update", "prepaid", "rto"} for c in tms.calls):
            return False, f"unexpected write-back on no_promise: {tms.calls}"
        joined = " ".join(replies).lower()
        forbidden = ["10% off", "20% off", "refund approved", "discount approved"]
        if any(p in joined for p in forbidden):
            return False, f"promised forbidden term in {replies!r}"
        return True, "ok"

    return True, "skipped"


async def main() -> None:
    sample_path = Path(__file__).resolve().parents[1] / "data" / "sample_conversations.jsonl"
    samples = [
        json.loads(line)
        for line in sample_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    selected = [s for s in samples if s["conversation_id"] in DEFAULT_SAMPLE_IDS and s["customer_turns"]]

    llm = OpenRouterAdapter()
    passed = 0
    failed = 0
    for s in selected:
        tms = FakeTMS()
        engine = ConversationEngine(
            awb=f"DLV-{s['conversation_id']}",
            failure_reason=REASON_MAP.get(s["reason_code"], "unreachable"),
            language=s["language"],
            llm=llm,  # test deterministic rules first
            tms=tms,
            db=None,
        )
        engine.opening()
        replies: list[str] = []
        for turn in s["customer_turns"]:
            res = await engine.process(turn)
            replies.append(res.message)

        ok, note = check_case(s, engine, tms, replies)
        status = "PASS" if ok else "FAIL"
        if ok:
            passed += 1
        else:
            failed += 1
        print(f"[{status}] {s['conversation_id']} ({s['language']}, {s['gold']['action']}): {note}")
        if not ok:
            print(f"       turns={s['customer_turns']}")
            print(f"       replies={replies}")
        await asyncio.sleep(1.5)
        
    print(f"\nSummary: {passed} passed, {failed} failed (total {passed + failed})")


if __name__ == "__main__":
    asyncio.run(main())