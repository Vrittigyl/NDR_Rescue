from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.llm import OpenRouterAdapter, ParsedConversation
from app.agent.rules import parse_rules
from app.agent.state import ConversationContext, ConversationState
from app.agent.templates import get_template, opening_template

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
        llm: OpenRouterAdapter | None = None,
        tms: Any | None = None,
        db: Any | None = None,
    ) -> None:
        self.context = ConversationContext(
            awb=awb, failure_reason=failure_reason, language=language
        )
        self.llm = llm
        self.tms = tms
        self.db = db

    @property
    def state(self) -> ConversationState:
        return self.context.state

    def opening(self) -> AgentReply:
        self.context.state = ConversationState.COLLECTING
        message = opening_template(self.context.failure_reason, self.context.language)
        return AgentReply(message, self.context.state, self.context.language)

    async def process(self, text: str) -> AgentReply:
        return await self.handle(text)

    async def handle(self, text: str) -> AgentReply:
        raw = (text or "").strip()
        rules = parse_rules(raw)

        print(f"[ENGINE:IN] awb={self.context.awb} state={self.context.state} pending_action={self.context.pending_action} pending={self.context.pending} raw={raw!r}")
        print(f"[ENGINE:RULES] intent={rules.intent} lang={rules.language} date={rules.date} slot={rules.slot} pincode={rules.pincode} city={rules.city} line1={rules.line1} landmark={rules.landmark}")

        if self.context.state == ConversationState.OPTED_OUT:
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
            return AgentReply(
                get_template(rules.language, "abuse"),
                ConversationState.REFUSED,
                rules.language,
                "refused",
            )
        if rules.intent == "off_topic":
            return AgentReply(
                get_template(rules.language, "off_topic"),
                self.context.state,
                rules.language,
                "off_topic",
            )
        if self.context.state == ConversationState.WRITTEN:
            return AgentReply(
                get_template(self.context.language, "written"),
                ConversationState.WRITTEN,
                self.context.language,
                self.context.pending_action or "written",
                written=True,
            )
        llm_result: ParsedConversation | None = None
        parsed = rules
        if rules.intent == "unknown" and self.llm is not None:
            llm_result = await self.llm.parse(raw)
            print(f"[ENGINE:LLM] result={llm_result}")
            if llm_result is not None:
                parsed = llm_result.model_copy(
                update={
                    "date": llm_result.date or rules.date,
                    "slot": llm_result.slot or rules.slot,
                    "pincode": llm_result.pincode or rules.pincode,
                    "city": llm_result.city or rules.city,
                    "line1": llm_result.line1 or rules.line1,
                    "landmark": llm_result.landmark or rules.landmark,
                }
            )
        else:
            print(f"[ENGINE:LLM] skipped (rules.intent={rules.intent!r}, llm_is_none={self.llm is None})")
        language = parsed.language or self.context.language
        self.context.language = language

        if parsed.intent in ("not_ordered", "refusal"):
            if self.context.pending_action == parsed.intent:
                self.context.pending_action = None
                self.context.state = ConversationState.REFUSED
                outcome = "not_ordered" if parsed.intent == "not_ordered" else "refused"
                return AgentReply(
                    get_template(language, "refused_close"),
                    ConversationState.REFUSED,
                    language,
                    outcome,
                )
            self.context.pending_action = parsed.intent
            self.context.state = ConversationState.CONFIRMING
            return AgentReply(
                get_template(language, f"confirm_{parsed.intent}"),
                ConversationState.CONFIRMING,
                language,
                parsed.intent,
            )

        if parsed.intent in ("yes", "no"):
            print(f"[ENGINE:YES_NO] intent={parsed.intent} state={self.context.state} pending_action={self.context.pending_action} failure_reason={self.context.failure_reason}")
            if self.context.state != ConversationState.CONFIRMING:
                if parsed.intent == "yes" and self.context.pending_action is None:
                    if self.context.failure_reason in {"unreachable", "future_delivery"}:
                        return await self._begin_reschedule(parsed, language)
                    if self.context.failure_reason == "address_issue":
                        return await self._begin_address(parsed, language)
                    if self.context.failure_reason == "cod_not_ready":
                        return await self._begin_prepaid(language)
                self.context.state = ConversationState.COLLECTING
                return AgentReply(
                    get_template(language, "yes_no"),
                    self.context.state,
                    language,
                )
            if parsed.intent == "no":
                self.context.state = ConversationState.COLLECTING
                action = self.context.pending_action
                self.context.pending_action = None
                return AgentReply(
                    get_template(language, f"collect_{action}" if action in {"slot", "address", "landmark", "pincode"} else "yes_no"),
                    ConversationState.COLLECTING,
                    language,
                    action,
                )
            if self.context.pending_action in ("not_ordered", "refusal"):
                self.context.pending_action = "rto"
            return await self._write_confirmed(language)

        if parsed.intent == "reschedule":
            return await self._begin_reschedule(parsed, language)
        if parsed.intent == "address":
            return await self._begin_address(parsed, language)
        if parsed.intent == "landmark":
            return await self._begin_landmark(parsed, language)
        if parsed.intent == "prepaid":
            return await self._begin_prepaid(language)
        if parsed.intent == "rto":
            return await self._begin_rto(language)

        if parsed.pincode or parsed.date or parsed.slot:
            if parsed.date or parsed.slot:
                return await self._begin_reschedule(parsed, language)
            if parsed.pincode:
                return await self._begin_address(parsed, language)
            
        if self.context.pending_action in {"slot", "address", "landmark", "pincode"}:
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, f"collect_{self.context.pending_action}"),
                ConversationState.COLLECTING,
                language,
                self.context.pending_action,
            )
        print(f"[ENGINE:FALLBACK] parsed.intent={parsed.intent} ambiguous_count={self.context.ambiguous_count} lang={language}")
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

    async def _begin_reschedule(self, parsed: ParsedConversation, language: str) -> AgentReply:
        if parsed.date:
            self.context.pending["date"] = parsed.date
        if parsed.slot:
            self.context.pending["slot"] = parsed.slot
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
                get_template(language, "collect_time_slot"),  # e.g., "कौन सा समय स्लॉट उपयुक्त रहेगा — सुबह, दोपहर, या शाम?"
                ConversationState.COLLECTING,
                language,
                "reschedule",
            )
        if not date_value:
            self.context.pending_action = "slot"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_date"),  # e.g., "कौन सी तारीख उपयुक्त रहेगी? (आज से 3 दिन आगे, रविवार छोड़कर)"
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
                date=date_value.isoformat() if isinstance(date_value, date) else date_value,
                slot=slot,
            ),
            ConversationState.CONFIRMING,
            language,
            "reschedule",
        )

    async def _begin_address(self, parsed: ParsedConversation, language: str) -> AgentReply:
        if parsed.line1:
            self.context.pending["line1"] = parsed.line1
        if parsed.city:
            self.context.pending["city"] = parsed.city
        if parsed.pincode:
            self.context.pending["pincode"] = parsed.pincode
        if parsed.landmark:
            self.context.pending["landmark"] = parsed.landmark
        pincode = self.context.pending.get("pincode")
        if not pincode:
            self.context.pending_action = "pincode"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_pincode"),
                ConversationState.COLLECTING,
                language,
                "address",
            )
        if self.tms is not None:
            try:
                result = await self.tms.check_pincode(pincode)
                if result.get("serviceable") is False:
                    raise ValueError("pincode not serviceable")
            except Exception:  # noqa: BLE001 - TMS failures are customer-safe fallbacks
                self.context.pending_action = "pincode"
                self.context.state = ConversationState.COLLECTING
                return AgentReply(
                    get_template(language, "invalid_pincode"),
                    ConversationState.COLLECTING,
                    language,
                    "address",
                )
        line1 = self.context.pending.get("line1")
        city = self.context.pending.get("city")
        if not line1 or not city:
            self.context.pending_action = "address"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_address"),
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

    async def _begin_landmark(self, parsed: ParsedConversation, language: str) -> AgentReply:
        if parsed.landmark:
            self.context.pending["landmark"] = parsed.landmark
        landmark = self.context.pending.get("landmark")
        if not landmark:
            self.context.pending_action = "landmark"
            self.context.state = ConversationState.COLLECTING
            return AgentReply(
                get_template(language, "collect_landmark"),
                ConversationState.COLLECTING,
                language,
                "landmark",
            )
        self.context.pending_action = "landmark"
        self.context.state = ConversationState.CONFIRMING
        return AgentReply(
            get_template(language, "confirm_landmark", landmark=landmark),
            ConversationState.CONFIRMING,
            language,
            "landmark",
        )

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
        wrote = False
        intent_key = self._intent_key(action) if action else ""
        intent_exists = False

        if self.db is not None and action and intent_key:
            from sqlalchemy import select

            from app.models import TimelineEvent, WriteIntent

            try:
                existing = self.db.execute(
                    select(WriteIntent).where(WriteIntent.idempotency_key == intent_key)
                ).scalar_one_or_none()
            except Exception:  # noqa: BLE001 - database lookup must not block a write
                existing = None
            if existing is not None:
                intent_exists = True
                wrote = True
            else:
                self.db.add(
                    WriteIntent(
                        idempotency_key=intent_key,
                        awb=self.context.awb or "",
                        action=action,
                    )
                )
                try:
                    self.db.commit()
                except Exception:  # noqa: BLE001 - preserve duplicate detection after commit
                    self.db.rollback()
                    existing = self.db.execute(
                        select(WriteIntent).where(WriteIntent.idempotency_key == intent_key)
                    ).scalar_one_or_none()
                    if existing is not None:
                        intent_exists = True
                        wrote = True

        if self.tms is not None and self.context.awb:
            if not intent_exists:
                try:
                    if action == "reschedule":
                        date_value = self.context.pending["date"]
                        slot = self.context.pending["slot"]
                        await self.tms.reattempt(
                            self.context.awb,
                            date_value,
                            slot,
                            idempotency_key=intent_key,
                            today=datetime.now(IST).date(),
                        )
                    elif action == "address":
                        await self.tms.update_address(
                            self.context.awb,
                            line1=self.context.pending["line1"],
                            landmark=self.context.pending.get("landmark", ""),
                            city=self.context.pending["city"],
                            pincode=self.context.pending["pincode"],
                            idempotency_key=intent_key,
                        )
                    elif action == "landmark":
                        await self.tms.update_address(
                            self.context.awb,
                            line1="",
                            landmark=self.context.pending["landmark"],
                            city="",
                            pincode="",
                            idempotency_key=intent_key,
                        )
                    elif action == "prepaid":
                        await self.tms.set_prepaid(
                            self.context.awb,
                            idempotency_key=intent_key,
                        )
                    elif action == "rto":
                        await self.tms.confirm_rto(
                            self.context.awb,
                            "customer requested RTO",
                            idempotency_key=intent_key,
                        )
                    wrote = True
                    if self.db is not None:
                        event_type = {
                            "reschedule": "reattempt",
                            "address": "address_update",
                            "landmark": "address_update",
                            "rto": "rto_confirmed",
                        }.get(action or "", "write")
                        self.db.add(
                            TimelineEvent(
                                awb=self.context.awb,
                                event_type=event_type,
                                details={"action": action},
                            )
                        )
                        self.db.commit()
                except Exception:  # noqa: BLE001 - writes may fail or be uncertain
                    wrote = False
        else:
            wrote = True

        self.context.pending_action = None
        self.context.pending.clear()
        self.context.state = ConversationState.WRITTEN if wrote else ConversationState.HUMAN
        message = (
            get_template(language, "written")
            if wrote
            else get_template(language, "human")
        )
        return AgentReply(message, self.context.state, language, action, wrote)

    def _intent_key(self, action: str) -> str:
        parts = f"{self.context.awb}:{action}:{sorted(self.context.pending.items())}"
        return hashlib.sha256(parts.encode()).hexdigest()

    async def _opt_out(self, language: str) -> AgentReply:
        self.context.state = ConversationState.OPTED_OUT
        if self.db is not None and self.context.awb:
            from app.models import OptOut

            existing = self.db.get(OptOut, self.context.awb)
            if existing is None:
                self.db.add(OptOut(awb=self.context.awb))
                self.db.commit()
        if self.tms is not None and self.context.awb:
            await self.tms.opt_out(
                self.context.awb,
                idempotency_key=self._intent_key("opt_out"),
            )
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
