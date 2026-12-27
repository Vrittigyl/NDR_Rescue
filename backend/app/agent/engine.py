from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.exc import SQLAlchemyError

from app.agent.llm import LLMAdapter, ParsedConversation
from app.agent.rules import parse_rules
from app.agent.state import ConversationContext, ConversationState
from app.agent.templates import get_template, opening_template
from app.tms.client import TMSError
import logging
logger = logging.getLogger(__name__)

IST = ZoneInfo("Asia/Kolkata")


@dataclass(frozen=True)
class AgentReply:
    message: str
    state: ConversationState
    language: str
    outcome: str | None = None
    written: bool = False


class ConversationEngine:
    def __init__(
        self,
        awb: str | None = None,
        failure_reason: str = "unreachable",
        language: str = "en",
        llm: LLMAdapter | None = None,
        tms: Any | None = None,
        db: Any | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.context = ConversationContext(
            awb=awb, failure_reason=failure_reason, language=language
        )
        self.llm = llm
        self.tms = tms
        self.db = db
        self.clock = clock or (lambda: datetime.now(IST))

    @property
    def state(self) -> ConversationState:
        return self.context.state

    def _now(self) -> datetime:
        current = self.clock()
        return (
            current.replace(tzinfo=IST)
            if current.tzinfo is None
            else current.astimezone(IST)
        )

    def opening(self) -> AgentReply:
        self.context.state = ConversationState.COLLECTING
        message = opening_template(self.context.failure_reason, self.context.language)
        return AgentReply(message, self.context.state, self.context.language)

    async def process(self, text: str) -> AgentReply:
        return await self.handle(text)

    async def handle(self, text: str) -> AgentReply:
        raw = (text or "").strip()
        rules = parse_rules(raw, self._now())

        if self.context.state == ConversationState.OPTED_OUT:
            if self.context.pending_action == "opt_out":
                return await self._opt_out(self.context.language)
            return AgentReply(
                "",
                ConversationState.OPTED_OUT,
                self.context.language,
                "opted_out",
            )
        if rules.intent == "stop":
            return await self._opt_out(rules.language)
        if rules.intent == "abuse":
            self.context.state = ConversationState.REFUSED
            self.context.pending_action = None
            return AgentReply(
                get_template(rules.language, "abuse"),
                ConversationState.REFUSED,
                rules.language,
                "refused",
            )
        llm_result: ParsedConversation | None = None
        parsed = rules
        if self.llm is not None and self._needs_llm(rules):
            llm_result = await self.llm.parse(raw)
            if llm_result is not None:
                intent = (
                    rules.intent if rules.intent != "unknown" else llm_result.intent
                )
                if llm_result.intent in {"stop", "abuse"}:
                    intent = llm_result.intent
                if (
                    rules.date or rules.slot or llm_result.date or llm_result.slot
                ) and intent in {"unknown", "not_ordered", "refusal"}:
                    intent = "reschedule"
                parsed = llm_result.model_copy(
                    update={
                        "intent": intent,
                        "language": rules.language
                        if rules.language != "en"
                        else llm_result.language,
                        "date": rules.date or llm_result.date,
                        "slot": rules.slot or llm_result.slot,
                        "pincode": rules.pincode or llm_result.pincode,
                        "line1": rules.line1 or llm_result.line1,
                        "landmark": rules.landmark or llm_result.landmark,
                        "city": None,
                    }
                )
        language = parsed.language or self.context.language
        self.context.language = language

        if parsed.intent in {"stop", "abuse"}:
            if parsed.intent == "stop":
                return await self._opt_out(language)
            self.context.state = ConversationState.REFUSED
            self.context.pending_action = None
            return AgentReply(
                get_template(language, "abuse"),
                ConversationState.REFUSED,
                language,
                "refused",
            )
        if parsed.intent == "no_promise":
            return AgentReply(
                get_template(language, "no_promise"),
                self.context.state,
                language,
                "no_promise",
            )
        if parsed.intent == "off_topic":
            return AgentReply(
                get_template(language, "off_topic"),
                self.context.state,
                language,
                "off_topic",
            )
        if self.context.state == ConversationState.WRITTEN and parsed.intent not in {
            "reschedule",
            "address",
            "landmark",
            "not_ordered",
            "refusal",
            "prepaid",
            "rto",
        }:
            return AgentReply(
                get_template(self.context.language, "written"),
                ConversationState.WRITTEN,
                self.context.language,
                "written",
                written=True,
            )

        if parsed.intent in ("not_ordered", "refusal"):
            self.context.pending_action = parsed.intent
            self.context.state = ConversationState.CONFIRMING
            return AgentReply(
                get_template(language, f"confirm_{parsed.intent}"),
                ConversationState.CONFIRMING,
                language,
                parsed.intent,
            )

        if parsed.intent in ("yes", "no"):
            if self.context.state != ConversationState.CONFIRMING:
                if parsed.intent == "yes" and self.context.pending_action is None:
                    if self.context.failure_reason in {
                        "unreachable",
                        "future_delivery",
                    }:
                        return await self._begin_reschedule(parsed, language)
                    if self.context.failure_reason == "address_issue":
                        return await self._begin_address(parsed, language)
                    if self.context.failure_reason == "cod_not_ready":
                        return await self._begin_prepaid(language)
                if self.context.pending_action in {"reschedule", "slot"}:
                    return await self._begin_reschedule(parsed, language)
                if self.context.pending_action == "address":
                    return await self._begin_address(parsed, language)
                self.context.state = ConversationState.COLLECTING
                return AgentReply(
                    get_template(language, "yes_no"), self.context.state, language
                )
            if parsed.intent == "no":
                self.context.state = ConversationState.COLLECTING
                action = self.context.pending_action
                if action in {"not_ordered", "refusal", "rto", "prepaid"}:
                    self.context.pending_action = None
                    return AgentReply(
                        get_template(language, "cancel_request"),
                        ConversationState.COLLECTING,
                        language,
                        action,
                    )
                return AgentReply(
                    get_template(language, "yes_no")
                    if action not in {"reschedule", "slot", "address"}
                    else get_template(
                        language,
                        "collect_slot"
                        if action in {"reschedule", "slot"}
                        else "collect_address_line1",
                    ),
                    ConversationState.COLLECTING,
                    language,
                    action,
                )
            if self.context.pending_action in ("not_ordered", "refusal"):
                self.context.pending_action = "rto"
            return await self._write_confirmed(language)

        if parsed.intent == "reschedule":
            return await self._begin_reschedule(parsed, language)
        if parsed.intent in {"address", "landmark"}:
            return await self._begin_address(parsed, language)
        if parsed.intent == "prepaid":
            return await self._begin_prepaid(language)
        if parsed.intent == "rto":
            return await self._begin_rto(language)

        if parsed.date or parsed.slot:
            return await self._begin_reschedule(parsed, language)
        if parsed.pincode or parsed.line1 or parsed.landmark:
            return await self._begin_address(parsed, language)
        if self.context.pending_action in {"reschedule", "slot"}:
            return await self._begin_reschedule(parsed, language)
        if self.context.pending_action == "address":
            return await self._begin_address(parsed, language)

        self.context.ambiguous_count += 1
        if self.context.ambiguous_count >= 2:
            self.context.state = ConversationState.HUMAN
            return AgentReply(
                get_template(language, "human"),
                ConversationState.HUMAN,
                language,
                "human",
            )
        self.context.state = ConversationState.COLLECTING
        return AgentReply(
            get_template(language, "yes_no"),
            ConversationState.COLLECTING,
            language,
        )

    def _needs_llm(self, parsed: ParsedConversation) -> bool:
        if parsed.intent == "unknown":
            return True
        if parsed.intent == "reschedule":
            return not (parsed.date or self.context.pending.get("date")) or not (
                parsed.slot or self.context.pending.get("slot")
            )
        if parsed.intent in {"address", "landmark"}:
            return not (parsed.line1 or self.context.pending.get("line1")) or not (
                parsed.pincode or self.context.pending.get("pincode")
            )
        return False

    def _merge_pending(self, parsed: ParsedConversation, keys: tuple[str, ...]) -> None:
        for key in keys:
            value = getattr(parsed, key)
            if value is not None and value != "":
                self.context.pending[key] = value

    @staticmethod
    def _next_valid_date(requested: date, today: date) -> date:
        latest = today + timedelta(days=3)
        start = min(max(requested, today), latest)
        for offset in range((latest - start).days + 1):
            candidate = start + timedelta(days=offset)
            if candidate.weekday() != 6:
                return candidate
        for offset in range((latest - today).days + 1):
            candidate = latest - timedelta(days=offset)
            if candidate.weekday() != 6:
                return candidate
        raise ValueError("No valid reattempt date in the allowed window")

    async def _begin_reschedule(
        self, parsed: ParsedConversation, language: str
    ) -> AgentReply:
        self._merge_pending(parsed, ("date", "slot"))
        today = self._now().date()
        proposed_date = self.context.pending.get("date")
        if isinstance(proposed_date, date):
            self.context.pending["date"] = self._next_valid_date(proposed_date, today)
        date_value = self.context.pending.get("date")
        slot = self.context.pending.get("slot")
        if not date_value and not slot:
            self.context.pending_action = "slot"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_slot"),
                ConversationState.COLLECTING,
                language,
                "reschedule",
            )
        if not slot:
            self.context.pending_action = "slot"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_time_slot"),
                ConversationState.COLLECTING,
                language,
                "reschedule",
            )
        if not date_value:
            self.context.pending_action = "slot"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_date"),
                ConversationState.COLLECTING,
                language,
                "reschedule",
            )
        self.context.pending_action = "reschedule"
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(
                language,
                "confirm_reschedule",
                date=date_value.isoformat()
                if isinstance(date_value, date)
                else date_value,
                slot=slot,
            ),
            ConversationState.CONFIRMING,
            language,
            "reschedule",
        )

    async def _begin_address(
        self, parsed: ParsedConversation, language: str
    ) -> AgentReply:
        self._merge_pending(parsed, ("line1", "landmark", "pincode"))
        pincode = self.context.pending.get("pincode")
        invalid_pincode = False
        if pincode and self.tms is not None:
            try:
                result = await self.tms.check_pincode(pincode)
                if result.get("serviceable") is False:
                    invalid_pincode = True
                    pincode = None
                    self.context.pending.pop("pincode", None)
                    self.context.pending.pop("city", None)
                else:
                    city = result.get("city")
                    if (
                        not city
                        and self.context.awb
                        and hasattr(self.tms, "get_shipment")
                    ):
                        shipment = await self.tms.get_shipment(self.context.awb)
                        city = (shipment.get("address") or {}).get("city")
                    if city:
                        self.context.pending["city"] = city
                    else:
                        self.context.pending.pop("city", None)
            except TMSError:
                self.context.state = ConversationState.HUMAN
                return AgentReply(
                    get_template(language, "human"),
                    ConversationState.HUMAN,
                    language,
                    "human",
                )
        if not pincode:
            self.context.pending_action = "pincode"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(
                    language,
                    "invalid_pincode"
                    if invalid_pincode
                    else (
                        "collect_address"
                        if not self.context.pending.get("line1")
                        else "collect_pincode"
                    ),
                ),
                ConversationState.COLLECTING,
                language,
                "address",
            )
        line1 = self.context.pending.get("line1")
        city = self.context.pending.get("city")
        if line1 and city:
            line1 = re.sub(
                rf"(?:[\s,]+){re.escape(str(city))}\s*$",
                "",
                line1,
                flags=re.IGNORECASE,
            ).strip()
            self.context.pending["line1"] = line1
        if not line1:
            self.context.pending_action = "address"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_address")
                if not pincode
                else get_template(language, "collect_address_line1"),
                ConversationState.COLLECTING,
                language,
                "address",
            )
        if not city:
            self.context.pending_action = "address"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_city"),
                ConversationState.COLLECTING,
                language,
                "address",
            )
        self.context.pending_action = "address"
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(
                language,
                "confirm_address",
                address=line1,
                landmark=self.context.pending.get("landmark", ""),
                city=city,
                pincode=pincode,
            ),
            ConversationState.CONFIRMING,
            language,
            "address",
        )

    async def _begin_landmark(
        self, parsed: ParsedConversation, language: str
    ) -> AgentReply:
        return await self._begin_address(parsed, language)

    async def _begin_prepaid(self, language: str) -> AgentReply:
        self.context.pending_action = "prepaid"
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(language, "confirm_prepaid"),
            ConversationState.CONFIRMING,
            language,
            "prepaid",
        )

    async def _begin_rto(self, language: str) -> AgentReply:
        self.context.pending_action = "rto"
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(language, "confirm_rto"),
            ConversationState.CONFIRMING,
            language,
            "rto",
        )

    async def _write_confirmed(self, language: str) -> AgentReply:
        action = self.context.pending_action
        intent_key = self._intent_key(action) if action else ""
        intent_exists = False

        if self.db is not None and action and intent_key:
            from sqlalchemy import select

            from app.models import WriteIntent

            try:
                existing = self.db.execute(
                    select(WriteIntent).where(WriteIntent.idempotency_key == intent_key)
                ).scalar_one_or_none()
                if existing is not None:
                    intent_exists = True
                else:
                    self.db.add(
                        WriteIntent(
                            idempotency_key=intent_key,
                            awb=self.context.awb or "",
                            action=action,
                        )
                    )
                    self.db.commit()
            except (TMSError, SQLAlchemyError, KeyError, ValueError) as exc:
                logger.exception(
                    "TMS write failed for awb=%s action=%s: %s",
                    self.context.awb,
                    action,
                    exc,
                )
                if self.db is not None:
                    self.db.rollback()
                return self._write_failed(language, action)

        if self.tms is None or not self.context.awb or not action:
            return self._write_failed(language, action)

        from app.models import TimelineEvent

        try:
            if intent_exists:
                shipment = await self.tms.get_shipment(self.context.awb)
                if not self._write_is_applied(action, shipment):
                    await self._send_write(action, intent_key)
            else:
                await self._send_write(action, intent_key)
            if self.db is not None:
                event_type = {
                    "reschedule": "reattempt",
                    "address": "address_update",
                    "landmark": "address_update",
                    "rto": "rto_confirmed",
                }.get(action, "write")
                self.db.add(
                    TimelineEvent(
                        awb=self.context.awb,
                        event_type=event_type,
                        details={"action": action},
                    )
                )
                self.db.commit()
        except (TMSError, SQLAlchemyError, KeyError, ValueError):
            if self.db is not None:
                self.db.rollback()
            return self._write_failed(language, action)

        self.context.pending_action = None
        self.context.pending.clear()
        self.context.state = ConversationState.WRITTEN
        return AgentReply(
            get_template(language, "written"),
            self.context.state,
            language,
            action,
            True,
        )

    def _write_failed(self, language: str, action: str | None) -> AgentReply:
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(language, "write_failed"),
            self.context.state,
            language,
            action,
        )

    async def _send_write(self, action: str, idempotency_key: str) -> None:
        assert self.context.awb is not None
        if action == "reschedule":
            await self.tms.reattempt(
                self.context.awb,
                self.context.pending["date"],
                self.context.pending["slot"],
                idempotency_key=idempotency_key,
                today=self._now().date(),
            )
        elif action in {"address", "landmark"}:
            await self.tms.update_address(
                self.context.awb,
                line1=self.context.pending.get("line1", ""),
                landmark=self.context.pending.get("landmark", ""),
                city=self.context.pending.get("city", ""),
                pincode=self.context.pending.get("pincode", ""),
                idempotency_key=idempotency_key,
            )
        elif action == "prepaid":
            await self.tms.set_prepaid(
                self.context.awb,
                idempotency_key=idempotency_key,
            )
        elif action == "rto":
            await self.tms.confirm_rto(
                self.context.awb,
                "customer requested RTO",
                idempotency_key=idempotency_key,
            )
        elif action == "opt_out":
            await self.tms.opt_out(
                self.context.awb,
                idempotency_key=idempotency_key,
            )
        else:
            raise ValueError("Unsupported conversation write")

    def _write_is_applied(self, action: str, shipment: dict[str, Any]) -> bool:
        if action == "reschedule":
            expected_date = self.context.pending["date"]
            expected = {
                "date": expected_date.isoformat()
                if isinstance(expected_date, date)
                else expected_date,
                "slot": self.context.pending["slot"],
            }
            return shipment.get("next_attempt") == expected
        if action in {"address", "landmark"}:
            address = shipment.get("address") or {}
            expected = {
                "line1": self.context.pending.get("line1", ""),
                "landmark": self.context.pending.get("landmark", ""),
                "city": self.context.pending.get("city", ""),
                "pincode": self.context.pending.get("pincode", ""),
            }
            return all(address.get(key, "") == value for key, value in expected.items())
        if action == "prepaid":
            return str(shipment.get("payment_mode", "")).lower() == "prepaid"
        if action == "rto":
            return str(shipment.get("status", "")).upper().startswith("RTO")
        if action == "opt_out":
            return shipment.get("opted_out") is True
        return False

    def _intent_key(self, action: str) -> str:
        parts = f"{self.context.awb}:{action}:{sorted(self.context.pending.items())}"
        return hashlib.sha256(parts.encode()).hexdigest()

    async def _opt_out(self, language: str) -> AgentReply:
        self.context.state = ConversationState.OPTED_OUT
        if self.db is not None and self.context.awb:
            from app.models import OptOut

            try:
                if self.db.get(OptOut, self.context.awb) is None:
                    self.db.add(OptOut(awb=self.context.awb))
                    self.db.commit()
            except SQLAlchemyError:
                self.db.rollback()
                self.context.pending_action = "opt_out"
                return AgentReply(
                    get_template(language, "write_failed"),
                    self.context.state,
                    language,
                    "opt_out",
                )
        if self.tms is None or not self.context.awb:
            self.context.pending_action = "opt_out"
            return AgentReply(
                get_template(language, "write_failed"),
                self.context.state,
                language,
                "opt_out",
            )
        intent_key = self._intent_key("opt_out")
        try:
            if self.db is not None:
                from sqlalchemy import select

                from app.models import TimelineEvent, WriteIntent

                intent = self.db.execute(
                    select(WriteIntent).where(WriteIntent.idempotency_key == intent_key)
                ).scalar_one_or_none()
                if intent is None:
                    self.db.add(
                        WriteIntent(
                            idempotency_key=intent_key,
                            awb=self.context.awb,
                            action="opt_out",
                        )
                    )
                    self.db.commit()
                    await self._send_write("opt_out", intent_key)
                else:
                    shipment = await self.tms.get_shipment(self.context.awb)
                    if not self._write_is_applied("opt_out", shipment):
                        await self._send_write("opt_out", intent_key)
            else:
                await self._send_write("opt_out", intent_key)
            if self.db is not None:
                self.db.add(
                    TimelineEvent(
                        awb=self.context.awb,
                        event_type="opt_out",
                        details={"action": "opt_out"},
                    )
                )
                self.db.commit()
        except (TMSError, SQLAlchemyError, KeyError, ValueError):
            if self.db is not None:
                self.db.rollback()
            self.context.pending_action = "opt_out"
            return AgentReply(
                get_template(language, "write_failed"),
                self.context.state,
                language,
                "opt_out",
            )
        self.context.pending_action = None
        return AgentReply(
            get_template(language, "stop"),
            ConversationState.OPTED_OUT,
            language,
            "opted_out",
        )

    def close(self) -> AgentReply:
        self.context.close()
        return AgentReply(
            "",
            ConversationState.CLOSED,
            self.context.language,
        )


ConversationAgent = ConversationEngine
